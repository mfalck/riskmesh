"""Complete backups: restore with history intact, also on another backend."""

import copy

import pytest

from riskmesh.domain import audit
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository


def test_backup_restores_everything_on_every_backend(svc):
    source = RiskService(MemoryRepository())
    seed_demo(source)
    source.create_user("admin", "admin", "correct horse battery")
    run = source.run_analysis(label="Q4")["run"]
    backup = source.backup_data()

    result = svc.restore_data(backup)
    assert result["verification"]["ok"], result["verification"]
    assert result["restored"]["audit_entry"] == backup["audit_head_seq"]
    assert svc.authenticate("admin", "correct horse battery")
    restored_run = svc.list_runs()[0]
    assert restored_run["label"] == "Q4" and restored_run["stale"] is False and restored_run["id"] == run["id"]
    svc.create_person("after restore")  # the chain continues on the new backend
    assert svc.verify_audit()["ok"]


def test_restore_refuses_damaged_files_and_non_empty_targets(svc):
    source = RiskService(MemoryRepository())
    source.create_person("A")
    backup = source.backup_data()
    tampered = copy.deepcopy(backup)
    tampered["content"]["person"][0]["name"] = "B"
    with pytest.raises(ValidationError, match="checksum"):
        svc.restore_data(tampered)
    svc.create_person("existing")
    with pytest.raises(ConflictError):
        svc.restore_data(backup)
    assert svc.restore_data(backup, force=True)["verification"]["ok"]
    assert [p.name for p in svc.list_persons()] == ["A"]


# -- a backup is checked completely before the target is touched ---------------------------------

def _backup():
    source = RiskService(MemoryRepository())
    source.create_person("A")
    source.create_person("B")
    return source.backup_data()


def _rehashed(backup):
    """As someone who rewrites a backup file would leave it: the checksum computed again."""
    backup["content_sha256"] = audit.sha256(backup["content"])
    return backup


def _refused(svc, backup, match):
    svc.create_person("existing")
    with pytest.raises(ValidationError, match=match):
        svc.restore_data(backup, force=True)
    # the target keeps its data and its chain, and the chain goes on from where it was
    assert [p.name for p in svc.list_persons()] == ["existing"]
    svc.create_person("after")
    assert svc.verify_audit()["ok"]


def test_a_rewritten_backup_is_not_restored_over_existing_data(svc):
    forged = copy.deepcopy(_backup())
    forged["content"]["person"][0]["name"] = "Mallory"
    _refused(svc, _rehashed(forged), "verification")


def test_a_record_added_to_a_backup_is_not_restored(svc):
    forged = copy.deepcopy(_backup())
    forged["content"]["person"].append({"id": "planted", "name": "Planted"})
    _refused(svc, _rehashed(forged), "verification")


@pytest.mark.parametrize("field, value", [("audit_head_seq", 999), ("audit_head_hash", "0" * 64)])
def test_the_declared_head_must_be_the_restored_head(svc, field, value):
    backup = copy.deepcopy(_backup())
    backup[field] = value
    _refused(svc, backup, "head")


@pytest.mark.parametrize("change, match", [
    (lambda b: b.update(format_version=2), "format version"),
    (lambda b: b["content"].update(no_such_data=[]), "does not know"),
    (lambda b: b["content"].update(person="not a list"), "list of records"),
    (lambda b: b["content"]["person"].append({"name": "no id"}), "list of records"),
    (lambda b: b["content"]["person"].append(dict(b["content"]["person"][0])), "same id twice"),
    (lambda b: b.update(content=[]), "content"),
])
def test_a_backup_of_an_unknown_shape_is_refused(svc, change, match):
    backup = copy.deepcopy(_backup())
    change(backup)
    if isinstance(backup["content"], dict):
        _rehashed(backup)
    _refused(svc, backup, match)


def test_a_backup_that_fails_verification_can_be_restored_on_purpose(svc):
    """To recover a system whose own verification already failed: restored, and the failure is reported."""
    forged = copy.deepcopy(_backup())
    forged["content"]["person"][0]["name"] = "Changed outside RiskMesh"
    result = svc.restore_data(_rehashed(forged), accept_failed_verification=True)
    assert not result["verification"]["ok"]
    assert sorted(p.name for p in svc.list_persons()) == ["B", "Changed outside RiskMesh"]


def test_the_command_line_refuses_a_rewritten_backup(tmp_path, capsys):
    import json

    from riskmesh.presentation.cli import main
    from riskmesh.storage.json_store import JsonRepository
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n', encoding="utf-8")
    forged = copy.deepcopy(_backup())
    forged["content"]["person"][0]["name"] = "Mallory"
    (tmp_path / "backup.json").write_text(json.dumps(_rehashed(forged)), encoding="utf-8")

    def restore(*flags):
        return main(["--config", str(cfg), "restore", str(tmp_path / "backup.json"), *flags])

    assert restore() == 1 and "failed verification and was not restored" in capsys.readouterr().err
    repo = JsonRepository(str(tmp_path / "data.json"))
    assert RiskService(repo).list_persons() == []
    repo.close()
    assert restore("--accept-failed-verification") == 2 and "VERIFICATION FAILED" in capsys.readouterr().out
