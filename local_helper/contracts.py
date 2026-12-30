"""Shared strict shape for archive reports."""
from pydantic import BaseModel, ConfigDict


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
