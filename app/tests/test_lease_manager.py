"""Tests for Lease ownership generation calculations."""
# Run via `pytest app/tests/test_lease_manager.py -v` from the root of the repo.
import pytest

from lease_manager import calculate_next_generation


@pytest.mark.parametrize(
    (
        "current_generation",
        "current_holder",
        "candidate_holder",
        "has_previous_owner",
        "expected",
    ),
    [
        pytest.param(0, "", "worker-a", False, 0,
                     id="new-lease"),

        pytest.param(4, "worker-a", "worker-b", True, 5,
                     id="different-holder"),

        pytest.param(4, "", "worker-b", True, 5,
                     id="released-lease"),

        pytest.param(4, "worker-a", "worker-a", True, 4,
                     id="same-holder"),
                     
        pytest.param(None, "", "worker-a", False, 0,
                     id="missing-generation"),
    ],
)
def test_calculate_next_generation(
    current_generation,
    current_holder,
    candidate_holder,
    has_previous_owner,
    expected,
):
    assert calculate_next_generation(
        current_generation=current_generation,
        current_holder=current_holder,
        candidate_holder=candidate_holder,
        has_previous_owner=has_previous_owner,
    ) == expected