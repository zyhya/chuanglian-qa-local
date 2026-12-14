"""Product-scoped references to reusable read-only business data."""

from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints


class DatasetInput(BaseModel):
    key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    environmentId: int = Field(gt=0)
    locator: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    referenceCount: int | None = Field(default=None, ge=0, le=2**53 - 1)
    enabled: bool = True
    revision: int | None = Field(default=None, ge=0)


def setup(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS product_datasets(
            id INTEGER PRIMARY KEY AUTOINCREMENT, productId INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            environmentId INTEGER NOT NULL REFERENCES environments(id) ON DELETE CASCADE,
            key TEXT NOT NULL, name TEXT NOT NULL, locator TEXT NOT NULL, referenceCount INTEGER,
            entry TEXT NOT NULL, terminal TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
            revision INTEGER NOT NULL DEFAULT 0, UNIQUE(productId, environmentId, key)
        )
    """)


def list_datasets(db, product_id):
    if not db.execute("SELECT 1 FROM products WHERE id=?", (product_id,)).fetchone():
        raise KeyError(product_id)
    return [dict(row) | {"enabled": bool(row["enabled"]), "currentEnvironment": bool(row["currentEnvironment"])}
            for row in db.execute("""
        SELECT d.id,d.productId,d.environmentId,d.key,d.name,d.locator,d.referenceCount,d.enabled,d.revision,
               d.entry=e.entry AND d.terminal=e.terminal AND e.enabled AS currentEnvironment
        FROM product_datasets d JOIN environments e ON d.environmentId=e.id
        WHERE d.productId=? ORDER BY d.name,d.id
    """, (product_id,))]


def save(db, product_id, body, dataset_id=None):
    env = db.execute("SELECT entry,terminal FROM environments WHERE id=? AND productId=?",
                     (body.environmentId, product_id)).fetchone()
    if not env:
        raise ValueError("请选择当前产品的测试环境")
    existing = db.execute("SELECT id FROM product_datasets WHERE productId=? AND environmentId=? AND key=?",
                          (product_id, body.environmentId, body.key)).fetchone()
    if existing and existing["id"] != dataset_id:
        raise ValueError("当前环境已存在相同标识的数据集")
    values = (body.environmentId, body.key, body.name, body.locator, body.referenceCount, env["entry"], env["terminal"], body.enabled)
    if dataset_id is None:
        dataset_id = db.execute("""
            INSERT INTO product_datasets(productId,environmentId,key,name,locator,referenceCount,entry,terminal,enabled)
            VALUES(?,?,?,?,?,?,?,?,?)
        """, (product_id, *values)).lastrowid
    else:
        updated = db.execute("""
            UPDATE product_datasets SET environmentId=?,key=?,name=?,locator=?,referenceCount=?,
            entry=?,terminal=?,enabled=?,revision=revision+1 WHERE id=? AND productId=? AND revision=?
        """, (*values, dataset_id, product_id, body.revision))
        if not updated.rowcount:
            raise ValueError("数据集已更新，请刷新后重试")
    return next(row for row in list_datasets(db, product_id) if row["id"] == dataset_id)


def candidates(db, job, wanted):
    product_id = job.get("productId")
    environments = {row["id"]: row for row in job.get("testEnvironments", [])}
    if not product_id or not wanted or not environments:
        return {}
    matched = {}
    for row in db.execute("""
        SELECT d.* FROM product_datasets d JOIN environments e ON d.environmentId=e.id AND e.productId=d.productId
        JOIN products p ON p.id=d.productId
        WHERE d.productId=? AND p.projectId=? AND d.enabled AND e.enabled
              AND d.entry=e.entry AND d.terminal=e.terminal
    """, (product_id, job.get("projectId"))):
        env = environments.get(row["environmentId"])
        key = row["key"]
        if (env and env.get("entry") == row["entry"] and env.get("terminal") == row["terminal"]
                and row["environmentId"] in wanted.get(key, ())):
            matched.setdefault(key, []).append({field: row[field] for field in ("environmentId", "name", "locator", "referenceCount")})
    return matched
