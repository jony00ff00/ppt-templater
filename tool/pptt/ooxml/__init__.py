"""Low-level helpers for reading PresentationML / DrawingML."""

from pptx.oxml.ns import qn

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
NSMAP = {"a": A, "p": P, "r": R, "c": C}

__all__ = ["qn", "A", "P", "R", "C", "NSMAP"]
