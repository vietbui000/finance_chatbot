from bot.ratelimit import RateLimiter


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_blocks_after_limit_and_recovers():
    clock = Clock()
    rl = RateLimiter(limit=3, window=60, clock=clock)
    assert all(rl.allow(1) for _ in range(3))
    assert not rl.allow(1)
    assert rl.allow(2)  # người khác không bị ảnh hưởng
    assert rl.retry_after(1) == 60
    clock.t = 60
    assert rl.allow(1)


def test_warns_once_per_block():
    rl = RateLimiter(limit=1, window=60, clock=Clock())
    rl.allow(1)
    assert not rl.allow(1)
    assert rl.should_warn(1)
    assert not rl.allow(1)
    assert not rl.should_warn(1)


def test_cleanup_forgets_idle_users():
    clock = Clock()
    rl = RateLimiter(limit=5, window=60, clock=clock)
    rl.allow(1)
    clock.t = 61
    rl.cleanup()
    assert rl._hits == {}
