"""Operations that own real orchestration, kept clear of Flask.

A service here captures the project it runs against, drives engine code, and
decides what gets persisted. Routes translate its results and exceptions into
HTTP; nothing in this package imports flask.
"""
