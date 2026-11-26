"""资料库接口：上传（大小 / 空文件 / 重复 / 不支持的格式）、列表筛选、改标签、票据预览与下载、删除。"""
import io

import pytest
from fastapi.testclient import TestClient

from app.config import settings

TEXT = ("# 第三章 树与二叉树\n\n二叉树由根结点和左右子树组成。遍历方式有先序、中序、后序三种，"
        "层序遍历借助队列完成。树的结构在操作系统和编译原理里都会用到。\n" * 4)


@pytest.fixture()
def client():
    import app.main as main
    from app.database import init_db
    init_db()
    with TestClient(main.app) as c:
        yield c


def _signup(client, name):
    r = client.post("/api/auth/register", json={"username": name, "password": "echo123456", "nickname": name})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _upload(client, headers, filename, data, **extra):
    files = [("files", (filename, io.BytesIO(data), "application/octet-stream"))]
    return client.post("/api/files/upload", headers=headers, files=files, data=extra)


def test_upload_list_filter_and_delete(client):
    h = _signup(client, "files_a")
    r = _upload(client, h, "数据结构-第3章-树与二叉树（课件）.md", TEXT.encode())
    assert r.status_code == 200, r.text
    res = r.json()["results"][0]
    assert res["ok"] and res["file"]["status"] == "ready", res
    assert res["file"]["chunk_count"] >= 1 and res["file"]["size_kb"] > 0
    assert res["file"]["tags"]["type"] in ("课件", "试题", "笔记", "论文", "资料")
    fid = res["file"]["id"]

    # 关键词搜索命中章节 / 文件名；类型筛选与汇总
    r = client.get("/api/files", params={"q": "二叉树"}, headers=h)
    assert [f["id"] for f in r.json()["items"]] == [fid]
    assert r.json()["summary"]["total"] == 1 and r.json()["summary"]["types"]
    assert client.get("/api/files", params={"q": "完全不存在的东西"}, headers=h).json()["total"] == 0
    assert client.get("/api/files", params={"type": "试题"}, headers=h).json()["total"] == 0

    # 改标签：类型不合法被拒；换课程（自动建课）；改关键词
    assert client.patch(f"/api/files/{fid}", json={"doc_type": "随便写的"}, headers=h).status_code == 400
    r = client.patch(f"/api/files/{fid}", json={"course_name": "数据结构", "doc_type": "课件", "keywords": ["树", "遍历"]},
                     headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["course"] == "数据结构" and r.json()["tags"]["type"] == "课件"
    assert client.get("/api/files", params={"type": "课件"}, headers=h).json()["total"] == 1

    assert client.delete(f"/api/files/{fid}", headers=h).json()["ok"] is True
    assert client.get("/api/files", headers=h).json()["total"] == 0


def test_upload_rejects_bad_files_and_duplicates(client, monkeypatch):
    h = _signup(client, "files_b")
    bad = _upload(client, h, "virus.exe", b"MZ" + b"\x00" * 100)
    assert not bad.json()["results"][0]["ok"] and "不支持" in bad.json()["results"][0]["error"]
    empty = _upload(client, h, "empty.pdf", b"")
    assert not empty.json()["results"][0]["ok"] and "为空" in empty.json()["results"][0]["error"]

    ok = _upload(client, h, "读书笔记.md", TEXT.encode()).json()["results"][0]
    assert ok["ok"]
    dup = _upload(client, h, "读书笔记.md", TEXT.encode()).json()["results"][0]
    assert not dup["ok"] and "已经有这份文件" in dup["error"]
    assert _upload(client, h, "读书笔记.md", TEXT.encode(), allow_duplicate="1").json()["results"][0]["ok"]

    # 超过大小上限：立即拒绝，且不在磁盘上留下文件
    monkeypatch.setattr(settings, "max_upload_mb", 0)
    big = _upload(client, h, "big.md", TEXT.encode()).json()["results"][0]
    assert not big["ok"] and "超过" in big["error"]


def test_foreign_course_and_other_user_are_isolated(client):
    a = _signup(client, "files_c")
    b = _signup(client, "files_d")
    course_b = client.post("/api/courses", json={"name": "别人的课"}, headers=b).json()["id"]
    fid = _upload(client, a, "我的笔记.md", TEXT.encode()).json()["results"][0]["file"]["id"]

    assert client.patch(f"/api/files/{fid}", json={"course_id": course_b}, headers=a).status_code == 404
    assert client.get(f"/api/files/{fid}", headers=b).status_code == 404
    assert client.get("/api/files", headers=b).json()["total"] == 0            # 列表里看不到别人的
    assert client.delete(f"/api/files/{fid}", headers=b).status_code == 404


def test_preview_and_download_use_short_lived_tickets(client):
    a = _signup(client, "files_e")
    b = _signup(client, "files_f")
    fid = _upload(client, a, "网页伪装.md", ("<script>alert(1)</script>\n" + TEXT).encode()).json()["results"][0]["file"]["id"]

    # 没有 Authorization 头、也没有票据：拒绝
    assert client.get(f"/api/files/{fid}/preview").status_code == 401

    r = client.post("/api/tickets", json={"paths": [f"/api/files/{fid}/preview", "/api/ddl"]}, headers=a)
    urls = r.json()["urls"]
    assert f"/api/files/{fid}/preview" in urls and "/api/ddl" not in urls     # 不在白名单里的路径不给票据
    url = urls[f"/api/files/{fid}/preview"]

    # 票据链接不带登录头也能打开；内容类型永远是纯文本，不会当成网页执行
    p = client.get(url)
    assert p.status_code == 200
    assert p.headers["content-type"].startswith("text/plain")
    assert p.headers["x-content-type-options"] == "nosniff"
    assert "<script>" in p.text

    ida, idb = _uid_of(a), _uid_of(b)
    # 改过的票据：无效
    assert client.get(url.replace("t=", "t=1.", 1)).status_code == 401
    # 把 A 的票据链接换成 B 的编号：签名是对着编号算的，对不上
    assert client.get(url.replace(f"u={ida}", f"u={idb}")).status_code == 401
    # 下载路径的票据不能用在预览路径上（票据绑定路径）
    dl = client.post("/api/tickets", json={"paths": [f"/api/files/{fid}/download"]}, headers=a).json()["urls"]
    assert client.get(dl[f"/api/files/{fid}/download"].replace("/download", "/preview")).status_code == 401
    # B 用自己的有效票据去开 A 的文件：票据是真的，但文件不是 B 的
    mine_b = client.post("/api/tickets", json={"paths": [f"/api/files/{fid}/preview"]}, headers=b).json()["urls"]
    assert client.get(mine_b[f"/api/files/{fid}/preview"]).status_code == 404

    # 带 Authorization 头照常可用；下载带附件头
    assert client.get(f"/api/files/{fid}/preview", headers=a).headers["content-type"].startswith("text/plain")
    d = client.get(f"/api/files/{fid}/download", headers=a)
    assert d.status_code == 200 and "attachment" in d.headers["content-disposition"]


def _uid_of(headers):
    from app.security import parse_token
    return parse_token(headers["Authorization"][7:])
