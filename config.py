from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/tomato_live"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret: str = "dev-secret-change-in-production"
    jwt_algorithm: str = "HS256"
    webhook_secret: str = "whsec_aiopen_r2_test"
    enable_eval: bool = True

    class Config:
        env_file = ".env"

settings = Settings()