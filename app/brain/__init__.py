"""Recall second brain: collect, understand, link and recall the owner's saved content.

The web process serves app.brain.api; the background worker (python -m
app.brain.worker) runs the pipeline. They talk only through the database.
"""
