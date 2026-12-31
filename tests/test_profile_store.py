from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.errors import ConfigError
from app.profile_store import ProfileParams, ProfileStore, params_schema, safe_name, set_field


@pytest.fixture()
def store(tmp_path: Path) -> ProfileStore:
    (tmp_path / "_template").mkdir()
    (tmp_path / "_template" / "profile_data.yaml").write_text("name: Your Name\ntotal_experience_years: 0\nlocation: Bengaluru\n")
    return ProfileStore(tmp_path)


def test_names_cannot_escape_the_profiles_dir(store: ProfileStore) -> None:
    assert safe_name("Jane Doe") == "Jane_Doe"
    for bad in ("", "   ", "../x", "a/../../b"):
        try:
            assert store.folder(bad).parent == store.root.resolve()  # sanitised into a harmless single folder name
        except ConfigError:
            pass


def test_create_update_read_roundtrip_keeps_comments(store: ProfileStore) -> None:
    d = store.create("Jane Doe", "Jane Doe")
    pd = d / "profile_data.yaml"
    pd.write_text(pd.read_text() + "# my hand written note\nnotice_period_days: 90   # TODO(user)\n")
    r = store.update("Jane_Doe", ProfileParams(current_ctc_lpa=12, notice_period_days=30, willing_to_relocate=False,
                                               preferred_locations=["Pune", "Hyderabad"], keywords="Java Developer, Backend",
                                               min_match_score=80))
    assert "# my hand written note" in pd.read_text() and "TODO(user)" not in pd.read_text()
    v = r["values"]
    assert (v["current_ctc_lpa"], v["expected_ctc_lpa"], v["notice_period_days"], v["willing_to_relocate"]) == (12, None, 30, False)
    assert v["preferred_locations"] == ["Pune", "Hyderabad"] and v["keywords"] == ["Java Developer", "Backend"]
    assert v["min_match_score"] == 80
    assert yaml.safe_load((d / "overrides.yaml").read_text())["search"]["keywords"] == ["Java Developer", "Backend"]


def test_reset_to_default_removes_the_key(store: ProfileStore) -> None:
    store.create("u")
    store.update("u", ProfileParams(current_ctc_lpa=20))
    assert store.read("u")["values"]["current_ctc_lpa"] == 20
    r = store.update("u", ProfileParams(current_ctc_lpa=None))
    assert r["values"]["current_ctc_lpa"] is None and "current_ctc_lpa" in r["defaulted"]


def test_validation_rejects_bad_input() -> None:
    for bad in ({"notice_period_days": 999}, {"current_ctc_lpa": -1}, {"min_match_score": 101},
                {"experience_min": 8, "experience_max": 3}, {"unknown": 1}):
        with pytest.raises(ValidationError):
            ProfileParams(**bad)


def test_credentials_are_write_only_and_private(store: ProfileStore) -> None:
    d = store.create("u")
    assert store.credentials_status("u") == {"email_set": False, "password_set": False, "linkedin_email_set": False, "linkedin_password_set": False}
    store.set_credentials("u", "a@b.com", 'p"ss#word')
    assert store.credentials_status("u") == {"email_set": True, "password_set": True, "linkedin_email_set": False, "linkedin_password_set": False}
    assert oct((d / ".env").stat().st_mode)[-3:] == "600"
    from dotenv import dotenv_values
    assert dotenv_values(d / ".env")["NAUKRI_PASSWORD"] == 'p"ss#word'
    with pytest.raises(ConfigError):
        store.set_credentials("u", "a@b.com", "x\ny")


def test_linkedin_and_naukri_logins_coexist_in_the_private_env(store: ProfileStore) -> None:
    d = store.create("u")
    store.set_credentials("u", "n@x.com", "naukri-pw")
    store.set_credentials("u", "l@x.com", 'li"pw#1', platform="linkedin")
    store.set_credentials("u", "n2@x.com", "naukri-pw2")  # updating one platform must not erase the other
    from dotenv import dotenv_values
    v = dotenv_values(d / ".env")
    assert (v["NAUKRI_EMAIL"], v["NAUKRI_PASSWORD"], v["LINKEDIN_EMAIL"], v["LINKEDIN_PASSWORD"]) == ("n2@x.com", "naukri-pw2", "l@x.com", 'li"pw#1')
    assert oct((d / ".env").stat().st_mode)[-3:] == "600"
    with pytest.raises(ConfigError):
        store.set_credentials("u", "a@b.com", "x", platform="facebook")


def test_delete_moves_instead_of_destroying(store: ProfileStore) -> None:
    store.create("u")
    moved = store.delete("u")
    assert moved.exists() and moved.name.startswith("_deleted_") and not store.exists("u")


def test_schema_describes_every_field() -> None:
    sch = {f["key"]: f for f in params_schema()}
    assert set(sch) == set(ProfileParams.model_fields)
    assert sch["notice_period_days"]["default"] is None and sch["notice_period_days"]["le"] == 180
    assert sch["preferred_locations"]["type"] == "list" and "approved" not in sch


def test_set_field_appends_missing_key() -> None:
    assert set_field("a: 1\n", "b", [1, "x y"]).endswith("b: [1, x y]\n")


def test_company_site_fields_roundtrip_and_validate(store: ProfileStore) -> None:
    store.create("u")
    r = store.update("u", ProfileParams(city="Pune", pincode="411001", gender="Female", date_of_birth="1996-05-04", external_create_accounts=False))
    v = r["values"]
    assert (v["city"], v["pincode"], v["gender"], v["date_of_birth"], v["external_create_accounts"]) == ("Pune", "411001", "Female", "1996-05-04", False)
    from app.config import ProfileData
    d = ProfileData(**{"total_experience_years": 0, **yaml.safe_load((store.folder("u") / "profile_data.yaml").read_text())})
    assert d.resolved_state() == "Maharashtra" and d.date_of_birth == "1996-05-04"
    for bad in ({"pincode": "12"}, {"date_of_birth": "04/05/1996"}, {"date_of_birth": "2999-01-01"}):
        with pytest.raises(ValidationError):
            ProfileParams(**bad)


def test_company_site_mode_is_a_per_user_setting_that_defaults_to_hybrid(store: ProfileStore) -> None:
    from app.config import SearchCfg
    d = store.create("u")
    assert store.read("u")["values"]["external_mode"] == SearchCfg().external_mode == "hybrid"
    store.update("u", ProfileParams(external_mode="agent"))
    assert yaml.safe_load((d / "overrides.yaml").read_text())["search"]["external_mode"] == "agent"
    assert SearchCfg(**{"external_mode": store.read("u")["values"]["external_mode"]}).external_mode == "agent"
    for bad in ("Agent!", "ai", "yes"):
        with pytest.raises(ValidationError):
            ProfileParams(external_mode=bad)
    field = next(f for f in params_schema() if f["key"] == "external_mode")  # the form shows it, in the company-site group
    assert field["group"] == "Company-site applications" and field["target"] == "search"
