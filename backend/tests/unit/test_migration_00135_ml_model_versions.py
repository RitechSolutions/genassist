"""Migration 00135: the versions table, the Active pointer and the v1 backfill.

Runs the migration's own upgrade(), downgrade() and backfill against a throwaway
Postgres database holding only the tables the migration reads. Skips when no
Postgres is reachable. Synthetic models only.
"""

import importlib.util
import json
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import make_url

from app.core.config.settings import settings

_BACKEND = Path(__file__).resolve().parents[2]
_MIGRATION_PATH = _BACKEND / "alembic" / "versions" / "00135_add_ml_model_versions.py"
_DRY_RUN_PATH = _BACKEND / "scripts" / "ml_model_versions_dry_run.py"

# Only what 00135 reads, in the shape the earlier migrations leave it.
_SCHEMA = """
CREATE TYPE model_type_enum AS ENUM ('LINEAR_REGRESSION', 'RANDOM_FOREST', 'XGBOOST');
CREATE TABLE files (id uuid PRIMARY KEY, is_deleted integer NOT NULL DEFAULT 0);
CREATE TABLE workflows (id uuid PRIMARY KEY, version varchar NOT NULL);
CREATE TABLE ml_model_pipeline_runs (id uuid PRIMARY KEY);
CREATE TABLE ml_models (
    id uuid PRIMARY KEY,
    name varchar(255) NOT NULL UNIQUE,
    description text NOT NULL DEFAULT '',
    model_type model_type_enum NOT NULL,
    pkl_file varchar(500),
    pkl_file_id varchar(500),
    features varchar[] NOT NULL,
    target_variable varchar(255) NOT NULL,
    inference_params jsonb,
    training_metrics jsonb,
    trained_by_workflow_id uuid,
    trained_by_node_id text,
    created_by uuid,
    updated_by uuid,
    created_at timestamptz DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamptz DEFAULT CURRENT_TIMESTAMP,
    is_deleted integer NOT NULL DEFAULT 0
);
"""


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def engine():
    server = make_url(settings.DATABASE_URL_SYNC)
    name = f"test_00135_{uuid.uuid4().hex[:12]}"
    admin = sa.create_engine(server.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    except sa.exc.OperationalError as e:
        admin.dispose()
        pytest.skip(f"no Postgres to run the migration against: {e.orig}")
    db = sa.create_engine(server.set(database=name))
    try:
        yield db
    finally:
        db.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def db(engine):
    """A fresh schema per test, at the revision before 00135."""
    with engine.begin() as conn:
        conn.execute(sa.text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
        conn.execute(sa.text(_SCHEMA))
    return engine


@pytest.fixture
def migration(monkeypatch):
    module = _load(_MIGRATION_PATH, "migration_00135")

    def run(engine, step: str):
        with engine.begin() as conn:
            monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(conn)))
            getattr(module, step)()

    module.run = run
    return module


def _file(conn, deleted=False) -> uuid.UUID:
    file_id = uuid.uuid4()
    conn.execute(sa.text("INSERT INTO files (id, is_deleted) VALUES (:id, :d)"), {"id": file_id, "d": int(deleted)})
    return file_id


def _model(conn, name, **cols) -> uuid.UUID:
    row = {
        "id": uuid.uuid4(),
        "name": name,
        "model_type": "LINEAR_REGRESSION",
        "features": ["a", "b"],
        "target_variable": "y",
        "pkl_file": None,
        "pkl_file_id": None,
        "inference_params": None,
        "training_metrics": None,
        "trained_by_workflow_id": None,
        "trained_by_node_id": None,
        "created_by": None,
        "is_deleted": 0,
        **cols,
    }
    for key in ("inference_params", "training_metrics"):
        if row[key] is not None:
            row[key] = json.dumps(row[key])
    conn.execute(
        sa.text(
            "INSERT INTO ml_models (id, name, model_type, features, target_variable, pkl_file, pkl_file_id,"
            " inference_params, training_metrics, trained_by_workflow_id, trained_by_node_id, created_by,"
            " is_deleted) VALUES (:id, :name, :model_type, :features, :target_variable, :pkl_file,"
            " :pkl_file_id, CAST(:inference_params AS jsonb), CAST(:training_metrics AS jsonb),"
            " :trained_by_workflow_id, :trained_by_node_id, :created_by, :is_deleted)"
        ),
        row,
    )
    return row["id"]


def _seed(engine) -> dict:
    """One model for each case the backfill tells apart."""
    with engine.begin() as conn:
        live, deleted_file = _file(conn), _file(conn, deleted=True)
        workflow = uuid.uuid4()
        conn.execute(sa.text("INSERT INTO workflows (id, version) VALUES (:id, '3.0')"), {"id": workflow})
        owner = uuid.uuid4()
        return {
            "uploaded": _model(
                conn, "synthetic uploaded", pkl_file_id=str(live), inference_params={"threshold": 0.5},
                training_metrics={"r2": 0.91}, created_by=owner,
            ),
            # A file id spelled with braces and capitals still names the file.
            "odd_spelling": _model(conn, "synthetic odd spelling", pkl_file_id="{" + str(live).upper() + "}"),
            "trained": _model(
                conn, "synthetic trained", pkl_file="/data/ml_models/synthetic.pkl",
                trained_by_workflow_id=workflow, trained_by_node_id="n2", training_metrics={},
            ),
            "no_file": _model(conn, "synthetic no file"),
            "deleted_file": _model(conn, "synthetic deleted file", pkl_file_id=str(deleted_file)),
            "unknown_file": _model(conn, "synthetic unknown file", pkl_file_id=str(uuid.uuid4())),
            "bad_file_id": _model(conn, "synthetic bad file id", pkl_file_id="not-a-uuid", pkl_file="/x.pkl"),
            "deleted_model": _model(conn, "synthetic deleted model", pkl_file="/y.pkl", is_deleted=1),
            "owner": owner,
        }


def _versions(engine) -> dict:
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT * FROM ml_model_versions")).mappings().all()
    return {row["model_id"]: dict(row) for row in rows}


def _pointers(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(sa.text("SELECT id, active_version_id FROM ml_models")).all())


class TestUpgrade:
    def test_every_live_model_with_a_file_gets_an_active_v1(self, db, migration):
        m = _seed(db)
        migration.run(db, "upgrade")

        versions, pointers = _versions(db), _pointers(db)
        assert set(versions) == {m["uploaded"], m["odd_spelling"], m["trained"]}
        for model_id, version in versions.items():
            assert version["version_number"] == 1
            assert version["stage"] == "candidate"
            assert version["source"] == "migration"
            assert pointers[model_id] == version["id"]

    def test_models_whose_file_is_gone_get_no_version(self, db, migration):
        m = _seed(db)
        migration.run(db, "upgrade")

        pointers = _pointers(db)
        for case in ("no_file", "deleted_file", "unknown_file", "bad_file_id", "deleted_model"):
            assert m[case] not in _versions(db), case
            assert pointers[m[case]] is None, case

    def test_v1_copies_the_model_row(self, db, migration):
        m = _seed(db)
        migration.run(db, "upgrade")

        with db.connect() as conn:
            same = conn.execute(sa.text(
                "SELECT bool_and(m.model_type = v.model_type AND m.features = v.features"
                " AND m.target_variable = v.target_variable"
                " AND m.pkl_file IS NOT DISTINCT FROM v.pkl_file"
                " AND m.pkl_file_id IS NOT DISTINCT FROM v.pkl_file_id"
                " AND m.inference_params IS NOT DISTINCT FROM v.inference_params"
                " AND m.training_metrics IS NOT DISTINCT FROM v.training_metrics"
                " AND m.trained_by_workflow_id IS NOT DISTINCT FROM v.trained_by_workflow_id"
                " AND m.trained_by_node_id IS NOT DISTINCT FROM v.trained_by_node_id)"
                " FROM ml_models m JOIN ml_model_versions v ON v.id = m.active_version_id"
            )).scalar_one()
        assert same is True
        uploaded = _versions(db)[m["uploaded"]]
        assert uploaded["created_by"] == m["owner"]
        assert uploaded["file_sha256"] is None

    def test_scores_and_the_training_workflow_version(self, db, migration):
        m = _seed(db)
        migration.run(db, "upgrade")

        versions = _versions(db)
        assert (versions[m["uploaded"]]["score_status"], versions[m["uploaded"]]["score_note"]) == ("scored", None)
        assert versions[m["odd_spelling"]]["score_status"] == "migrated"
        # Empty metrics are no scores.
        assert versions[m["trained"]]["score_status"] == "migrated"
        assert versions[m["trained"]]["score_note"] == "Migrated, not scored"
        assert versions[m["trained"]]["trained_by_workflow_version"] == "3.0"
        assert versions[m["uploaded"]]["trained_by_workflow_version"] is None

    def test_a_second_version_number_for_a_model_is_refused(self, db, migration):
        m = _seed(db)
        migration.run(db, "upgrade")

        with pytest.raises(sa.exc.IntegrityError):
            with db.begin() as conn:
                conn.execute(sa.text(
                    "INSERT INTO ml_model_versions (id, model_id, version_number, stage, model_type, features,"
                    " target_variable, score_status, source) SELECT gen_random_uuid(), model_id, 1, 'candidate',"
                    " model_type, features, target_variable, 'migrated', 'migration'"
                    " FROM ml_model_versions WHERE model_id = :id"
                ), {"id": m["uploaded"]})


class TestRunningTwice:
    def test_the_backfill_changes_nothing_the_second_time(self, db, migration):
        _seed(db)
        migration.run(db, "upgrade")
        before_versions, before_pointers = _versions(db), _pointers(db)

        with db.begin() as conn:
            migration.backfill(conn)

        assert _versions(db) == before_versions
        assert _pointers(db) == before_pointers

    def test_a_model_added_before_the_second_run_gets_its_v1_and_no_other_changes(self, db, migration):
        _seed(db)
        migration.run(db, "upgrade")
        before = _versions(db)

        with db.begin() as conn:
            added = _model(conn, "synthetic added later", pkl_file="/z.pkl")
            migration.backfill(conn)

        after = _versions(db)
        assert set(after) == set(before) | {added}
        assert {k: after[k] for k in before} == before
        assert _pointers(db)[added] == after[added]["id"]


class TestDowngrade:
    def test_removes_the_table_and_pointer_and_leaves_models_as_they_were(self, db, migration):
        _seed(db)
        with db.connect() as conn:
            before = conn.execute(sa.text("SELECT * FROM ml_models ORDER BY id")).all()

        migration.run(db, "upgrade")
        migration.run(db, "downgrade")

        with db.connect() as conn:
            assert conn.execute(sa.text("SELECT to_regclass('ml_model_versions')")).scalar_one() is None
            assert conn.execute(sa.text("SELECT * FROM ml_models ORDER BY id")).all() == before

    def test_upgrade_works_again_after_a_downgrade(self, db, migration):
        _seed(db)
        migration.run(db, "upgrade")
        first = {k: v["pkl_file_id"] for k, v in _versions(db).items()}
        migration.run(db, "downgrade")
        migration.run(db, "upgrade")

        assert {k: v["pkl_file_id"] for k, v in _versions(db).items()} == first


class TestDryRun:
    def test_predicts_what_the_upgrade_writes_and_writes_nothing(self, db, migration):
        m = _seed(db)
        dry_run = _load(_DRY_RUN_PATH, "ml_model_versions_dry_run")

        with db.connect() as conn:
            before = dry_run.report(conn, migration)
            assert conn.execute(sa.text("SELECT to_regclass('ml_model_versions')")).scalar_one() is None
        assert before["live"] == 7
        assert before["already_versioned"] == 0
        assert before["will_get_v1"] == 3
        assert {model_id for model_id, _ in before["no_version_file_missing"]} == {
            str(m[c]) for c in ("no_file", "deleted_file", "unknown_file", "bad_file_id")
        }

        migration.run(db, "upgrade")
        with db.connect() as conn:
            after = dry_run.report(conn, migration)
        assert after["already_versioned"] == len(_versions(db)) == before["will_get_v1"]
        assert after["will_get_v1"] == 0


class TestActiveVersionKey:
    def test_added_not_valid_then_validated_by_00136(self, db, migration, monkeypatch):
        _seed(db)
        migration.run(db, "upgrade")
        validated = (
            "SELECT convalidated FROM pg_constraint WHERE conname = 'ml_models_active_version_id_fkey'"
        )
        with db.connect() as conn:
            assert conn.execute(sa.text(validated)).scalar_one() is False

        follow_up = _load(_MIGRATION_PATH.with_name("00136_validate_ml_model_active_version_key.py"), "migration_00136")
        with db.begin() as conn:
            monkeypatch.setattr(follow_up, "op", Operations(MigrationContext.configure(conn)))
            follow_up.upgrade()
        with db.connect() as conn:
            assert conn.execute(sa.text(validated)).scalar_one() is True

    def test_the_key_is_enforced_before_it_is_validated(self, db, migration):
        m = _seed(db)
        migration.run(db, "upgrade")
        with pytest.raises(sa.exc.IntegrityError):
            with db.begin() as conn:
                conn.execute(
                    sa.text("UPDATE ml_models SET active_version_id = :v WHERE id = :id"),
                    {"v": uuid.uuid4(), "id": m["no_file"]},
                )
