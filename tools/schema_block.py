# >>> schema-version (generated from tools/schema_block.py by tools/sync_calendar.py; edit it there, not here)
# The files the skills pass to each other carry a top-level "schema" number (see SCHEMAS.md).
# A file without the key is version 1 (older files). A newer or malformed number is refused.
SCHEMA_VERSION = 1


def schema_problem(doc, what):
    """None when this tool may read doc, else a message naming `what` (the file) to show the user."""
    if not isinstance(doc, dict) or "schema" not in doc:
        return None
    v = doc["schema"]
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        return ("%s has \"schema\": %s, which is not a whole number from 1 up. Not guessing what it "
                "means: fix or remove that key (this tool writes schema %d)." % (what, json.dumps(v), SCHEMA_VERSION))
    if v > SCHEMA_VERSION:
        return ("%s is schema %d, but this tool only knows schema %d (the file was written by a newer "
                "day-trader-skill). Update the plugin before using this file; not guessing at a newer format."
                % (what, v, SCHEMA_VERSION))
    return None
# <<< schema-version
