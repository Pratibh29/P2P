from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class Clock:
    now_value: datetime | None = None

    def now(self) -> datetime:
        if self.now_value is not None:
            return self.now_value
        return datetime.now(UTC)
