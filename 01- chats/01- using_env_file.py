KEY = "SOME_KEY"

import os
value = os.getenv(KEY)
print(f"{KEY}={value}")

from dotenv import load_dotenv
load_dotenv()
value = os.getenv(KEY)
print(f"{KEY}={value}")