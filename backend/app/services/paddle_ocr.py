"""Run PaddleOCR in the app process or via a dedicated Python environment."""

import json
import sys
from threading import Lock

_engine = None
_lock = Lock()


def available() -> bool:
    try:
        import paddle  # noqa: F401
        from paddleocr import PaddleOCR  # noqa: F401
    except (ImportError, OSError):
        return False
    return True


def read_text(path: str) -> str:
    global _engine
    with _lock:
        if _engine is None:
            from paddleocr import PaddleOCR
            try:
                _engine = PaddleOCR(lang="ch", use_angle_cls=False, det_db_unclip_ratio=1.8, show_log=False)
            except TypeError:
                _engine = PaddleOCR(lang="ch", use_angle_cls=False, det_db_unclip_ratio=1.8)
        result = _engine.ocr(path, cls=False)
    lines = []
    for item in (result[0] or []) if result else []:
        try:
            lines.append(item[1][0])
        except (TypeError, IndexError):
            continue
    return "\n".join(lines)


if __name__ == "__main__":
    from contextlib import redirect_stdout

    with redirect_stdout(sys.stderr):
        text = read_text(sys.argv[1])
    print(json.dumps(text, ensure_ascii=True), flush=True)
