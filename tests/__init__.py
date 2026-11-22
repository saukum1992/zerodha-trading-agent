import warnings

# Suppress transient ResourceWarnings from third-party urllib3 connection attempts in offline test environments
warnings.filterwarnings("ignore", category=ResourceWarning)
