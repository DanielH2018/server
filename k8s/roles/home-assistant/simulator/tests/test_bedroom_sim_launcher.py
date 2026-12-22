"""The launcher reads the Home Assistant release from the role's own Dockerfile."""

import re

import pytest
from bedroom_sim import DOCKERFILE, home_assistant_version


def test_the_simulator_runs_the_release_the_role_ships():
    version = home_assistant_version(DOCKERFILE.read_text())
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)


def test_a_dockerfile_without_that_base_image_is_refused():
    with pytest.raises(SystemExit, match="no homeassistant base image"):
        home_assistant_version("FROM alpine:3.23\n")
