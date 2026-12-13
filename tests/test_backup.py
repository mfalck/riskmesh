"""Complete backups: restore with history intact, also on another backend."""

import copy

import pytest

from riskmesh.domain import audit
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import AnalysisRun, ApiToken
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.services.users import token_hash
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


def test_restore_never_brings_back_tokens(svc):
    """
    Tokens are not compared with the audit trail, so a rewritten backup (checksum recomputed)
    could give an existing user a token whose secret the writer knows. Restore drops them all.
    """
    source = RiskService(MemoryRepository())
    admin = source.create_user("admin", "admin", "correct horse battery")
    real_key, _ = source.issue_token(admin.id, "api", name="nightly script")
    backup = source.backup_data()

    forged = copy.deepcopy(backup)
    known = "rm_invented-test-token-not-a-secret"
    forged["content"][ApiToken.kind] = [
        ApiToken(user_id=admin.id, token_hash=token_hash(known), token_type="api", name="x").to_dict(),
        source.list_tokens()[0].to_dict(),  # an older backup that still held the real key
    ]
    result = svc.restore_data(_rehashed(forged))
    assert svc.resolve_token(known) is None and svc.resolve_token(real_key) is None
    assert svc.list_tokens() == [] and result["tokens_not_restored"] == 2
    assert result["verification"]["ok"], result["verification"]
    assert svc.authenticate("admin", "correct horse battery").id == admin.id  # logging in still works
    assert ApiToken.kind not in backup["content"]  # and new backups hold none


# -- runs: their figures are reused as the current result, so they are verified too ---------------

def _with_run():
    source = RiskService(MemoryRepository())
    seed_demo(source)
    run = source.run_analysis(label="Board")["run"]
    source.label_run(run["id"], "Board, final")
    return source, run


def test_a_run_whose_figures_were_changed_in_a_backup_is_not_restored(svc):
    source, run = _with_run()
    assert source.verify_audit()["ok"]
    forged = copy.deepcopy(source.backup_data())
    row = next(r for r in forged["content"][AnalysisRun.kind] if r["id"] == run["id"])
    row["report"]["inherent"]["expected_annual_loss"] = 1.0
    _refused(svc, _rehashed(forged), "changed outside RiskMesh")


def test_a_run_added_to_a_backup_is_not_restored(svc):
    source, run = _with_run()
    forged = copy.deepcopy(source.backup_data())
    extra = copy.deepcopy(next(r for r in forged["content"][AnalysisRun.kind] if r["id"] == run["id"]))
    extra["id"], extra["number"] = "added-run", 99
    forged["content"][AnalysisRun.kind].append(extra)
    _refused(svc, _rehashed(forged), "not in the audit log")


def test_a_run_changed_in_the_storage_is_found(svc):
    seed_demo(svc)
    run = svc.run_analysis()["run"]
    stored = svc.repo.get(AnalysisRun, run["id"])
    stored.report = {**stored.report, "note": "edited"}
    svc.repo.save(stored)
    errors = svc.verify_audit()["data_errors"]
    assert {"entity_type": AnalysisRun.kind, "entity_id": run["id"],
            "error": "changed outside RiskMesh (differs from the last audited state)"} in errors


def test_runs_made_before_their_state_was_recorded_still_verify(svc, monkeypatch):
    seed_demo(svc)
    with monkeypatch.context() as m:  # as an older RiskMesh recorded a run: without its state
        m.setattr(audit, "state_hash", lambda entity: None)
        old = svc.run_analysis()["run"]
    assert next(e for e in svc.repo.list(audit.AuditEntry) if e.entity_id == old["id"]).state_hash is None
    assert svc.verify_audit()["ok"]
    restored = RiskService(MemoryRepository())
    assert restored.restore_data(svc.backup_data())["verification"]["ok"]


def test_two_workspaces_with_the_same_data_do_not_share_remembered_results():
    """The time an answer takes cannot tell one workspace what another has just calculated."""
    from riskmesh.services.memo import MEMO
    a, b = RiskService(MemoryRepository()), RiskService(MemoryRepository())
    seed_demo(a)
    b.restore_data(a.backup_data())
    calls = []
    a._remembered("probe", {}, None, lambda: calls.append("a") or 1)
    b._remembered("probe", {}, None, lambda: calls.append("b") or 1)
    assert calls == ["a", "b"]
    MEMO.clear()
