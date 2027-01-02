from __future__ import annotations

from app.modules.blog.application.service import BlogApplicationService
from app.modules.blog.domain.ports import BlogRepositoryPort
from app.modules.blog.infrastructure.repository import SqlAlchemyBlogRepository

__all__ = [
    "build_blog_service",
    "get_blog_repository_port",
]


def get_blog_repository_port() -> BlogRepositoryPort:
    return SqlAlchemyBlogRepository()


def build_blog_service(
    blog: BlogRepositoryPort | None = None,
) -> BlogApplicationService:
    return BlogApplicationService(blog=blog if blog is not None else get_blog_repository_port())
