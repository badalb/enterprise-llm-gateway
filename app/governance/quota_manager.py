from dataclasses import dataclass


@dataclass
class TokenQuota:
    total: int
    consumed: int = 0
    reserved: int = 0

    @property
    def available(self):
        return max(0, self.total - self.consumed - self.reserved)

    @property
    def utilization(self):
        return self.consumed / self.total
