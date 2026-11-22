import warnings

# Suppress transient ResourceWarnings from third-party urllib3 connection attempts in offline test environments
warnings.filterwarnings("ignore", category=ResourceWarning)

# Activate test isolation across all unit tests
import tests._isolation  # noqa: F401, E402
