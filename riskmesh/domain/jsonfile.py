"""
Reading a JSON file that is data (an export to import, a backup to restore): one meaning, or an error
(coremesh.jsondata). Every place that reads such a file (API, command line, desktop app) uses loads_object().
"""

from coremesh.jsondata import MAX_DEPTH, loads_object

__all__ = ["MAX_DEPTH", "loads_object"]
