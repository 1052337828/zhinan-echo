"""按路径导入文件的权限边界。

对话里的「把这个路径的文件导入」会把一个服务器本地路径交给后端去读。不加限制的话，
任何登录用户都能让智能体去读服务器上任意位置的文件，所以这里只放行几个明确的目录。
"""
from __future__ import annotations

import re
from pathlib import Path

from ..config import settings
from .parser import SUPPORTED_EXT

# 所有被拒绝的路径都用同一句话：不能让人通过报错内容（或报错与不报错的差别）推断出
# 服务器上有哪些目录、某个文件是否存在
GENERIC_DENIAL = ("只能导入「导入目录」里的文件（数据目录下的 imports/、seed_files/ 等）。"
                  "其他位置的文件请直接在「资料库」页面上传，或让管理员把它加进 IMPORT_DIRS。")


def allowed_import_roots() -> list[Path]:
    """允许导入的目录（都解析成真实路径，符号链接会被展开）。

    默认包含：数据目录下的 imports/ 和 seed_files/，以及项目的「学习资料」目录；
    另外可用 .env 的 IMPORT_DIRS 追加，多个目录用逗号或分号分隔（请写绝对路径）。
    """
    roots = [Path(settings.data_dir) / "imports", Path(settings.data_dir) / "seed_files"]
    roots += [Path(p.strip()) for p in re.split(r"[;,]", settings.import_dirs or "") if p.strip()]
    from .seed import _find_materials_dir
    materials = _find_materials_dir()
    if materials is not None:
        roots.append(Path(materials))
    out = []
    for r in roots:
        try:
            r = r.resolve()
        except (OSError, RuntimeError):          # 路径里有非法字符或符号链接成环
            continue
        if r.is_dir() and r not in out:
            out.append(r)
    return out


def resolve_importable_path(raw: str) -> tuple[Path | None, str]:
    """判断一个路径能否导入。可以则返回 (真实路径, "")，否则返回 (None, 给用户看的原因)。"""
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        return None, "没有提供文件路径。把文件放进导入目录后，把它的完整路径发给我。"
    try:
        # 不做 expanduser：由服务端把 ~ 展开成运行账号的家目录，等于替对方探路
        candidate = Path(text)
        if not candidate.is_absolute():
            return None, GENERIC_DENIAL
        path = candidate.resolve()               # 展开 .. 和符号链接，再和白名单比较
    except (OSError, RuntimeError):
        return None, GENERIC_DENIAL
    # 先查白名单，再查文件是否存在、格式是否支持。顺序反过来（或把系统报错原样返回），
    # 就会变成「探测服务器上有没有某个文件」的口子
    if not any(path.is_relative_to(root) for root in allowed_import_roots()):
        return None, GENERIC_DENIAL
    # 走到这里说明路径已经在导入目录之内，下面的提示不会泄露目录以外的任何信息
    if not path.is_file():
        return None, (f"在导入目录里没有找到这个文件：{text}。请确认文件名，"
                      "或者直接把文件拖进「资料库」的上传区。")
    if path.suffix.lower() not in SUPPORTED_EXT:
        return None, f"暂不支持 {path.suffix or '该'} 格式。支持 PDF / Word / PPT / TXT / Markdown / 图片。"
    return path, ""
