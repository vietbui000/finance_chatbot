import io
import logging

from core.log import RedactFilter, redact

FAKE_TOKEN = "123456789:AA" + "x" * 33


def _logger(buf: io.StringIO) -> logging.Logger:
    h = logging.StreamHandler(buf)
    h.addFilter(RedactFilter())
    log = logging.getLogger("test_redact")
    log.handlers[:] = [h]
    log.propagate = False
    return log


def test_redact_message_and_key_value():
    assert FAKE_TOKEN not in redact(f"bot{FAKE_TOKEN}/getMe")
    assert redact("password=abc123") == "password=***"


def test_redact_traceback():
    buf = io.StringIO()
    log = _logger(buf)
    try:
        raise RuntimeError(f"https://api.telegram.org/bot{FAKE_TOKEN}/getUpdates")
    except RuntimeError:
        log.error("lỗi mạng", exc_info=True)
    out = buf.getvalue()
    assert "RuntimeError" in out  # traceback vẫn còn
    assert FAKE_TOKEN not in out
    assert "<telegram-token>" in out


def test_setup_logging_without_console(monkeypatch, tmp_path):
    """pythonw: sys.stderr là None → không lỗi, chỉ ghi file."""
    import logging
    import sys

    from core import log as L

    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(L, "LOG_DIR", tmp_path)
    L.setup_logging("INFO")
    logging.getLogger("x").info("xin chào")
    handlers = logging.getLogger().handlers
    assert all(isinstance(h, logging.FileHandler) for h in handlers) and handlers
    for h in handlers:
        h.flush()
    assert "xin chào" in (tmp_path / "app.log").read_text(encoding="utf-8")
