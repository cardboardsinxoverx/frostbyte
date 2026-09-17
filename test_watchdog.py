"""fb_watchdog: the app's own log, signals and forced exit.

The module exists so that when FrostByte wedges or dies there is something on
disk that says why, and a polite way to end it that still ends it. These pin
the parts of that which can be proven without a desktop: what the log keeps,
which signals it takes over, and what a forced exit takes down with it.
"""
import fb_watchdog as W


def test_the_app_log_is_capped_by_size(tmp_path, monkeypatch):
    """Rotation was per launch only, so a long session (or a memory watch
    dumping stacks) grew one frostbyte.log without limit."""
    monkeypatch.setattr(W, "_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(W, "_LOG_FP", None)
    monkeypatch.setattr(W, "_LOG_PATH", "")
    path = W.open_log()
    try:
        W._LOG_FP.write("x" * 3000 + "\n")
        assert W.cap_log(max_mb=0.001) is True
        W._LOG_FP.write("after the cap\n")
        W._LOG_FP.flush()
        live = open(path, encoding="utf-8").read()
        moved = open(path + ".1", encoding="utf-8").read()
        assert "x" * 3000 in moved and "x" * 3000 not in live
        assert "continued" in live and live.rstrip().endswith("after the cap")
        assert W.cap_log(max_mb=0.001) is False      # under the cap again
    finally:
        W._LOG_FP.close()
