"""Bounded synthesis transport profiles; no DSP or provider dependencies."""


def pack_bytes(prefix):
    # Two complete32second mixes, five stems each, matched copies and source jobs.
    # Other accepted pack limits retain their original64MiBmeaning.
    return (96 if prefix == "integration-revision-audition" else 64) * 1024 * 1024


def archive_bytes(prefix):
    return pack_bytes(prefix) + 1024 * 1024
