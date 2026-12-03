"""Source adapters. Importing this package registers every normalizer.

Permitted sources only (specs.md): official APIs, public ATS endpoints,
RSS, and job-alert emails in my own mailbox. No request to LinkedIn or
Indeed is made from anywhere in this package.
"""

from jobpipe.sources import greenhouse

__all__ = ["greenhouse"]
