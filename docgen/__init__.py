from PIL import Image

# Pillow's decompression-bomb guard exists to protect a service rendering
# untrusted uploads from strangers -- docgen only ever rasterizes the
# user's own local PDFs/docx files (docgen/samples/compare_to_source.py,
# pixel_diff.py, render_via_libreoffice.py), including a real multi-page
# invoice whose stitched side-by-side/diff comparison images can
# legitimately exceed Pillow's default limit. Disabled package-wide so a
# real, large document doesn't hard-fail with DecompressionBombError.
Image.MAX_IMAGE_PIXELS = None
