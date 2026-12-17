__version__ = "0.1.0"

# PIL reads iPhone HEIC everywhere fernkam opens images: thumbnails, the
# viewer, search indexing, Cull, export.
from pillow_heif import register_heif_opener

register_heif_opener()
