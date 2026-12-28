"""Pagination primitives for list APIs."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["PageMeta", "PageParams", "PagedResponse"]


class PageParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class PageMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class PagedResponse[T](BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[T]
    page: PageMeta
