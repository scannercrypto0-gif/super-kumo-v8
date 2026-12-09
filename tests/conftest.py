"""Options for explicitly selecting the stacked Track A integration fixture."""


def pytest_addoption(parser):
    parser.addoption('--cycle3-checkout', help='Path to the pinned Track A fixture checkout')
