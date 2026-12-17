"""Admin deep links resolve to the tenant-scoped session/message target."""

from __future__ import annotations

import pytest

from packages.quality.errors import QualityError
from packages.quality.resolve import parse_quality_link

SID = "6255b8a0-6995-4e97-bfea-42602f8e912f"


def test_admin_and_console_session_links() -> None:
    for path in ("admin", "console"):
        target = parse_quality_link(
            url=f"https://parkinson.spootnik.online/{path}/sessions?session={SID}&trace=1881"
        )
        assert target.session_id == SID
        assert target.message_id == 1881


def test_session_link_without_trace_is_a_candidate_request() -> None:
    target = parse_quality_link(url=f"/admin/sessions?session={SID}")
    assert target.session_id == SID
    assert target.message_id is None


def test_path_session_and_explicit_message_are_accepted() -> None:
    target = parse_quality_link(
        url=f"/admin/sessions/{SID}?trace=12",
        message_id=None,
    )
    assert target.session_id == SID
    assert target.message_id == 12

    explicit = parse_quality_link(session_id=SID, message_id=7)
    assert explicit.session_id == SID
    assert explicit.message_id == 7


def test_explicit_values_win_and_url_is_optional() -> None:
    target = parse_quality_link(
        url=f"/admin/sessions?session={SID}&trace=10",
        session_id="another-session",
        message_id=11,
    )
    assert target.session_id == "another-session"
    assert target.message_id == 11


@pytest.mark.parametrize(
    "url",
    [
        "https://parkinson.spootnik.online/admin/sessions",
        "https://parkinson.spootnik.online/admin/sessions?session=" + SID + "&trace=abc",
        "https://parkinson.spootnik.online/admin/sessions?trace=1",
        "https://parkinson.spootnik.online/other?session=" + SID,
    ],
)
def test_bad_links_are_rejected_with_machine_code(url: str) -> None:
    with pytest.raises(QualityError) as exc:
        parse_quality_link(url=url)
    assert exc.value.code == "INVALID_LINK"
    assert exc.value.status_code == 422
