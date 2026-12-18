"""Two complete, consecutive, single-room heating burns. Never replayed on restart."""

from collections import deque

# The independent heating and hot-water sensors can report a handoff in either order.
HANDOFF_SECONDS = 5


class BurnWindow:
    def __init__(self, minutes: int, burn_minutes: int) -> None:
        self.window = minutes * 60
        self.limit = burn_minutes * 60
        self.burns: deque[tuple[float, float]] = deque(maxlen=2)
        self.reset()

    def reset(self) -> None:
        self.room: str | None = None
        self.last: float | None = None
        self.flame: bool | None = None
        self.started: float | None = None
        self.burns.clear()

    def observe(self, at: float, room: str | None, flame: bool | None) -> None:
        """Room is absent if demand is ambiguous, interrupted, or DHW is active."""
        if room != self.room or (self.last is not None and at < self.last):
            self.reset()
        if room is None or flame is None:
            self.reset()
            return
        self.room = room
        self.last = at
        if self.flame is False and flame:
            self.started = at
        elif self.flame and not flame:
            if self.started is not None and 0 < at - self.started < self.limit:
                self.burns.append((self.started, at))
            else:
                self.burns.clear()
            self.started = None
        self.flame = flame

    @property
    def deadline(self) -> float | None:
        if len(self.burns) == 2 and self.burns[-1][1] - self.burns[0][0] <= self.window:
            return self.burns[-1][1] + HANDOFF_SECONDS
        return None

    @property
    def valid_until(self) -> float | None:
        """A reserved pair must not gain time while awaiting a throttled write."""
        if self.deadline is not None:
            return self.burns[0][0] + self.window + HANDOFF_SECONDS + 1
        return None

    def ready(self, at: float) -> bool:
        deadline = self.deadline
        return deadline is not None and deadline <= at <= self.valid_until
