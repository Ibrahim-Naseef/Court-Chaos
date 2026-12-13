import os
import tempfile

# Must be set before the app is imported.
os.environ["LLM_PROVIDER"] = "mock"
os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["ENABLE_SEARCH"] = "0"
os.environ["RATE_LIMIT_PER_MIN"] = "1000"
os.environ["MAX_CASES_PER_DAY"] = "1000"
os.environ["ACCESS_TOKEN"] = ""
os.environ["MAX_CASES_PER_IP_PER_DAY"] = "1000"
