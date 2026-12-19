import pytest

from constructiq.examples.synthetic_building import BuildingParams, build_project


@pytest.fixture(scope="session")
def small_building():
    return build_project(BuildingParams(floors=2))


@pytest.fixture(scope="session")
def tiny_building():
    return build_project(BuildingParams(floors=1, wall_sectors=2, slab_sectors=1))
