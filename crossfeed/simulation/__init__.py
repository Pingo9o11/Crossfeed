"""Everything synthetic lives here: tapes, orders, fills and planted data defects.

Keeping all generators in one package makes provenance auditable. Any result
that touched this package is simulated, and ``data`` and ``wake`` never import it.
"""
