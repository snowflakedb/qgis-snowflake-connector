"""Local grid / mine maps feature (custom Cartesian CRS for GEOMETRY SRIDs).

Kept separate from the core connector: the only shared-code hooks are the
CRS resolver call in the vector provider, the spatial filter / Processing
algorithms, and the opt-in "Mine grids" group in the connection dialog.
"""
