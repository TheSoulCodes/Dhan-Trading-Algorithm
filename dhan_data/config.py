import logging
from pydantic_settings import BaseSettings, SettingsConfigDict

# Configure standard scalable logging
logger = logging.getLogger("dhan_data")
logger.setLevel(logging.INFO)
handler = logging.StreamHandler()
formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
handler.setFormatter(formatter)
if not logger.hasHandlers():
    logger.addHandler(handler)

class DhanConfig(BaseSettings):
    client_id: str
    access_token: str
    
    # Environment variables overrides (e.g., DHAN_CLIENT_ID)
    model_config = SettingsConfigDict(env_prefix="DHAN_", env_file=".env", extra="ignore")

def get_config() -> DhanConfig:
    return DhanConfig()
