"""Positive and negative fixtures for every FAST-ARCH rule."""

from pathlib import Path

import architecture
from common import Config
from conftest import write

GOOD_FEATURE = {
    "app/product/model/product_model_db.py": "from app.core.models import Base\n\n\nclass Product(Base):\n    pass\n",
    "app/product/model/product_model_domain.py": "from app.product.model.product_model_db import Product\n",
    "app/product/product_dao.py": "from sqlalchemy import select\n\nfrom app.product.model.product_model_db import Product\n\n\n"
    "class ProductDao:\n    def by_id(self):\n        return select(Product)\n",
    "app/product/product_repository.py": "from sqlalchemy.ext.asyncio import AsyncSession\n\nfrom app.product.product_dao import ProductDao\n\n\n"
    "class ProductRepository:\n    def __init__(self, session: AsyncSession, dao: ProductDao):\n        self.session = session\n"
    "        self.dao = dao\n\n    async def get(self):\n        await self.session.execute(self.dao.by_id())\n"
    "        await self.session.flush()\n",
    "app/product/product_service.py": "from fastapi import Depends, Request\n\nfrom app.core.models import Base\n"
    "from app.product.product_dao import ProductDao\nfrom app.product.product_repository import ProductRepository\n\n\n"
    "class ProductService:\n    def __init__(self, repo: ProductRepository):\n        self.repo = repo\n\n"
    "    async def get(self, request: Request):\n        return await self.repo.get()\n\n\n"
    "def build_product_service(session):\n    return ProductService(ProductRepository(session, ProductDao()))\n",
    "app/product/product_router.py": "from fastapi import APIRouter\n\nfrom app.product.product_service import ProductService\n\n"
    "router = APIRouter()\n",
    "app/product/product_jobs.py": "from app.product.product_service import build_product_service\n",
    "app/project/api_key/api_key_service.py": "from app.project.api_key.api_key_repository import ApiKeyRepository\n",
    "app/project/api_key/api_key_repository.py": "class ApiKeyRepository:\n    pass\n",
    "app/core/model_registry.py": "import app.product.model.product_model_db  # noqa: F401\n",
    "main.py": "from fastapi import FastAPI\n\nfrom app.app_router import router as app_router\n\napp = FastAPI()\n"
    "app.include_router(app_router)\n",
}


def rules(root: Path) -> list[str]:
    return sorted(f.rule_id for f in architecture.check(Config.load(root)))


def build(root: Path, overrides: dict[str, str] | None = None) -> None:
    for rel, text in {**GOOD_FEATURE, **(overrides or {})}.items():
        write(root, rel, text)


def test_clean_feature_has_no_findings(project: Path) -> None:
    build(project)
    assert rules(project) == []


CASES = {
    "FAST-ARCH-001": {"app/product/product_router.py": "from app.product.product_dao import ProductDao\n"},
    "FAST-ARCH-002": {
        "app/product/product_service.py": "from app.product.product_dao import ProductDao\n\n\n"
        "class ProductService:\n    dao = ProductDao()\n"
    },
    "FAST-ARCH-003": {"app/product/product_router.py": "async def r(session):\n    await session.execute('x')\n"},
    "FAST-ARCH-004": {"app/product/product_dao.py": "from sqlalchemy.ext.asyncio import AsyncSession\n"},
    "FAST-ARCH-005": {"app/product/product_repository.py": "async def save(session):\n    await session.commit()\n"},
    "FAST-ARCH-006": {"app/product/product_repository.py": "from app.product.product_service import ProductService\n"},
    "FAST-ARCH-007": {"app/core/helpers.py": "from app.product.product_service import ProductService\n"},
    "FAST-ARCH-008": {"app/product/product_service.py": "from fastapi import HTTPException\n"},
    "FAST-ARCH-009": {"app/product/product_dao.py": "from fastapi import Request\n"},
    "FAST-ARCH-010": {"app/product/product_service.py": "import boto3\n"},
    "FAST-ARCH-011": {
        "app/product/product_router.py": "from fastapi import APIRouter\n\nrouter = APIRouter()\n"
        "other = APIRouter()\nrouter.include_router(other)\n"
    },
    "FAST-ARCH-013": {"app/product/helpers_misc.py": "X = 1\n"},
    "FAST-ARCH-014": {"app/product/product_jobs.py": "from app.product.product_repository import ProductRepository\n"},
}


def test_each_rule_has_a_negative_fixture(project: Path) -> None:
    build(project)
    for rule, overrides in CASES.items():
        for rel, text in overrides.items():
            original = (project / rel).read_text() if (project / rel).exists() else None
            write(project, rel, text)
            try:
                found = rules(project)
                assert rule in found, f"{rule} not reported, got {found}"
            finally:
                if original is None:
                    (project / rel).unlink()
                else:
                    (project / rel).write_text(original)


def test_import_cycle_is_reported(project: Path) -> None:
    build(
        project,
        {
            "app/product/product_dao.py": "from app.product.model.product_model_domain import X\n",
            "app/product/model/product_model_domain.py": "from app.product.product_dao import ProductDao\n",
        },
    )
    assert "FAST-ARCH-012" in rules(project)


def test_type_checking_imports_do_not_make_cycles(project: Path) -> None:
    """Two models referencing each other for relationships is fine when one side imports under TYPE_CHECKING."""
    build(
        project,
        {
            "app/category/model/category_model_db.py": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
            "    from app.product.model.product_model_db import Product\n",
            "app/product/model/product_model_db.py": "from app.category.model.category_model_db import Category\n",
        },
    )
    assert rules(project) == []


def test_layer_rules_still_apply_under_type_checking(project: Path) -> None:
    build(
        project,
        {
            "app/product/model/product_model_db.py": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
            "    from app.product.product_service import ProductService\n",
        },
    )
    assert rules(project) == ["FAST-ARCH-006"]


def test_baseline_hides_known_violations_only(project: Path) -> None:
    build(project, CASES["FAST-ARCH-001"])
    cfg = Config.load(project)
    architecture.write_baseline(cfg, architecture.check(cfg))
    known = architecture.load_baseline(cfg)
    assert all(architecture.fingerprint(f) in known for f in architecture.check(cfg))
    write(
        project,
        "app/product/product_router.py",
        "from app.product.product_dao import ProductDao\nfrom app.product.product_repository import R\n",
    )
    new = [f for f in architecture.check(cfg) if architecture.fingerprint(f) not in known]
    assert [f.rule_id for f in new] == ["FAST-ARCH-001"]
