from types import SimpleNamespace
from typing import Any

from recipe_kitchen.db.add_recipe import add_recipe
from recipe_kitchen.schemas.recipe import Ingredient, RecipeCreate, Step


class FakeDb:
    """Minimal Supabase stand-in holding recipes keyed by job id."""

    def __init__(self, existing_job_id: str | None = None) -> None:
        self.recipes: list[dict[str, Any]] = []
        if existing_job_id:
            self.recipes.append({"id": "first", "extraction_meta": {"job_id": existing_job_id}})
        self.inserts = 0

    def table(self, name: str) -> FakeTableQuery:
        return FakeTableQuery(self, name)


class FakeTableQuery:
    def __init__(self, db: FakeDb, name: str) -> None:
        self.db = db
        self.name = name
        self.job_id: str | None = None
        self.payload: Any = None

    def select(self, *_: Any) -> FakeTableQuery:
        return self

    def eq(self, column: str, value: Any) -> FakeTableQuery:
        if column == "extraction_meta->>job_id":
            self.job_id = value
        return self

    def order(self, *_: Any) -> FakeTableQuery:
        return self

    def limit(self, _: int) -> FakeTableQuery:
        return self

    def insert(self, payload: Any) -> FakeTableQuery:
        self.payload = payload
        return self

    def delete(self) -> FakeTableQuery:
        return self

    def execute(self) -> SimpleNamespace:
        if self.name == "recipes" and self.payload is None:
            rows = [r for r in self.db.recipes if r["extraction_meta"].get("job_id") == self.job_id]
            return SimpleNamespace(data=rows, error=None)
        if self.name == "recipes":
            self.db.inserts += 1
            row = {"id": f"new-{self.db.inserts}", **self.payload}
            self.db.recipes.append(row)
            return SimpleNamespace(data=[row], error=None)
        if self.payload is not None:
            return SimpleNamespace(data=self.payload, error=None)
        return SimpleNamespace(data=[], error=None)


def _recipe(job_id: str | None) -> RecipeCreate:
    return RecipeCreate(
        transcript_en="Fry fish",
        ingredients=[Ingredient(name="fish", evidence="fish", source="caption")],
        steps=[Step(order=1, instruction="Fry", evidence="fry", source="caption")],
        extraction_meta={"job_id": job_id} if job_id else {},
    )


def test_saving_the_same_job_twice_returns_the_first_recipe() -> None:
    db = FakeDb(existing_job_id="job-1")
    saved = add_recipe(_recipe("job-1"), client=db)  # pyright: ignore[reportArgumentType]
    assert saved["id"] == "first"
    assert db.inserts == 0


def test_a_new_job_inserts_a_recipe() -> None:
    db = FakeDb()
    saved = add_recipe(_recipe("job-2"), client=db)  # pyright: ignore[reportArgumentType]
    assert saved["id"] == "new-1"
    assert db.inserts == 1


def test_recipes_without_a_job_id_are_never_deduplicated() -> None:
    db = FakeDb()
    add_recipe(_recipe(None), client=db)  # pyright: ignore[reportArgumentType]
    add_recipe(_recipe(None), client=db)  # pyright: ignore[reportArgumentType]
    assert db.inserts == 2
