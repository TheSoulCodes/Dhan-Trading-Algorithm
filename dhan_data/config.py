import logging

from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("dhan_data")


def configure_logging(level: int = logging.INFO) -> None:
    """Attach a default stream handler to the dhan_data logger. Safe to call
    multiple times; the application entrypoint should invoke this once."""
    logger.setLevel(level)
    if logger.hasHandlers():
        return
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    )
    logger.addHandler(handler)


class DhanConfig(BaseSettings):
    client_id: str
    access_token: str

    # Environment variable overrides (e.g., DHAN_CLIENT_ID).
    model_config = SettingsConfigDict(env_prefix="DHAN_", env_file=".env", extra="ignore")


def get_config() -> DhanConfig:
    return DhanConfig()
