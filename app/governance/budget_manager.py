from dataclasses import dataclass
from decimal import Decimal


@dataclass
class Budget:
    total: Decimal
    warning_threshold: Decimal
    consumed: Decimal = Decimal(0)
    reserved: Decimal = Decimal(0)

    @property
    def available(self):
        return max(Decimal(0), self.total - self.consumed - self.reserved)

    @property
    def utilization(self):
        return self.consumed / self.total

    @property
    def warning(self):
        return self.consumed + self.reserved >= self.total * self.warning_threshold
