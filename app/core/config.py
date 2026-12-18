from pydantic import SecretStr
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GATEWAY_", env_file=".env", extra="ignore")

    execution_mode: Literal["mock"] = "mock"

    engineering_key: SecretStr | None = None
    customer_support_key: SecretStr | None = None
    analytics_key: SecretStr | None = None
    trace_console: bool = False
