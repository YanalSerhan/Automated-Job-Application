"""jobpipe -- personal job application pipeline.

Stage order (see specs.md):
    profile -> sources -> normalize -> store -> score -> tailor -> queue
            -> submit -> track
"""

__version__ = "0.1.0"
