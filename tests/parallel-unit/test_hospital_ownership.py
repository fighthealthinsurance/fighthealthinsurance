"""Hospitals that report a private equity owner: the bundled list, and the
script that builds it from Medicare's files (scripts/pe_hospitals/)."""

import importlib.util
from pathlib import Path

import pytest

from fighthealthinsurance.hospital_ownership import load_ownership

SCRIPT = (
    Path(__file__).resolve().parent.parent.parent
    / "scripts"
    / "pe_hospitals"
    / "build_pe_hospitals.py"
)


@pytest.fixture(scope="module")
def builder():
    spec = importlib.util.spec_from_file_location("build_pe_hospitals", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _owner(**changes) -> dict[str, str]:
    return {
        "ENROLLMENT ID": "O1",
        "PRIVATE EQUITY COMPANY - OWNER": "Y",
        "ROLE TEXT - OWNER": "5% OR GREATER INDIRECT OWNERSHIP INTEREST",
        "ORGANIZATION NAME - OWNER": "EXAMPLE PARTNERS VII-A LP",
        **changes,
    }


def _enrollment(**changes) -> dict[str, str]:
    return {
        "ENROLLMENT ID": "O1",
        "CCN": "123456",
        "DOING BUSINESS AS NAME": "HOSPITAL OF THE EXAMPLE, LLC",
        "ORGANIZATION NAME": "EXAMPLE OPERATIONS LLC",
        "CITY": "SPRINGFIELD",
        "STATE": "OH",
        "SUBGROUP - REHABILITATION": "Y",
        **changes,
    }


def test_builder_keeps_a_hospital_that_reports_a_private_equity_owner(builder):
    assert builder.build([_owner()], [_enrollment()]) == [
        {
            "ccn": "123456",
            "name": "Hospital of the Example",
            "city": "Springfield",
            "state": "OH",
            "kind": "Rehabilitation hospital",
            "owners": ["Example Partners VII-A LP"],
        }
    ]


@pytest.mark.parametrize(
    "owner",
    [
        {"PRIVATE EQUITY COMPANY - OWNER": "N"},
        {"PRIVATE EQUITY COMPANY - OWNER": ""},
        # Lending to a hospital isn't owning it.
        {"ROLE TEXT - OWNER": "5% OR GREATER MORTGAGE INTEREST"},
        {"ROLE TEXT - OWNER": "5% OR GREATER SECURITY INTEREST"},
    ],
)
def test_builder_leaves_out_a_hospital_without_a_private_equity_owner(builder, owner):
    assert builder.build([_owner(**owner)], [_enrollment()]) == []


@pytest.mark.parametrize("ccn", ["36S020", "46TA05"])
def test_builder_leaves_out_a_unit_inside_another_hospital(builder, ccn):
    assert builder.build([_owner()], [_enrollment(CCN=ccn)]) == []


def test_builder_uses_the_legal_name_when_there_is_no_trade_name(builder):
    [hospital] = builder.build(
        [_owner()], [_enrollment(**{"DOING BUSINESS AS NAME": ""})]
    )
    assert hospital["name"] == "Example Operations"


def test_every_listed_hospital_names_its_reported_owners():
    for hospitals in load_ownership().by_state.values():
        for hospital in hospitals:
            assert hospital.owners, hospital.name


def test_the_count_matches_the_list():
    ownership = load_ownership()
    assert ownership.count == sum(len(h) for h in ownership.by_state.values())


def test_states_are_spelled_out():
    assert all(len(state) > 2 for state in load_ownership().by_state)


def test_most_listed_hospitals_are_rehabilitation_hospitals():
    # The page says so; a rebuild that changes it needs the page changed too.
    ownership = load_ownership()
    rehabilitation = sum(
        hospital.kind == "Rehabilitation hospital"
        for hospitals in ownership.by_state.values()
        for hospital in hospitals
    )
    assert rehabilitation > ownership.count / 2
