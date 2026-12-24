"""Scripts that run inside the home stack's containers.

They are copied into the stack directory and mounted read-only, so they use only the
standard library and never import the rest of Pebbo.
"""
