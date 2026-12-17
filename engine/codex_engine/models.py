from collections.abc import Iterator, Mapping
from enum import Enum
from typing import Annotated, Any, Literal, Optional
from uuid import UUID, uuid4
from pydantic import BaseModel, BeforeValidator, Field, PrivateAttr, StringConstraints

class CodexBlockType(str, Enum):
    """Enum for the different types of blocks in a codex."""
    H1 = "h1"
    H2 = "h2"
    H3 = "h3"
    H4 = "h4"
    H5 = "h5"
    H6 = "h6"
    P = "p"
    IMAGE = "image"
    WIDGET = "widget"
    LI = "li"
    CAPTION = "caption"


class CodexBBox(BaseModel):
    """Represents a bounding box with coordinates (x0, y0, x1, y1)."""
    x0: float
    y0: float
    x1: float
    y1: float


class CodexStyle(BaseModel):
    """Specialized model for CSS-like block styles to reduce memory overhead."""
    font_size: Optional[float] = None
    font_weight: Optional[str] = None
    line_height: Optional[float] = None
    color: Optional[str] = None
    text_align: Optional[str] = None
    margin_top: Optional[float] = None
    margin_bottom: Optional[float] = None
    font_family: Optional[str] = None
    text_decoration: Optional[str] = None
    font_style: Optional[str] = None


# Block id format (docs/phase-2/CONTRACTS.md section 2): 1-64 chars of
# [A-Za-z0-9_-]. The parser generates UUID strings, the editor "b-<10 chars>";
# both match. Keep in sync with supabase/scripts/sql_manifest_schema.py.
BLOCK_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


def new_block_id() -> str:
    """A fresh block id (a UUID4 string, which satisfies BLOCK_ID_PATTERN)."""
    return str(uuid4())


def _uuid_to_str(value: Any) -> Any:
    # Older callers pass uuid.UUID objects; store them as their canonical string.
    return str(value) if isinstance(value, UUID) else value


BlockId = Annotated[str, StringConstraints(pattern=BLOCK_ID_PATTERN), BeforeValidator(_uuid_to_str)]


def _is_none(value: Any) -> bool:
    return value is None


def _is_empty(value: Any) -> bool:
    return not value


class CodexListInfo(BaseModel):
    """List membership of an `li` block.

    Consecutive `li` blocks with the same `list_id` form one list; `depth`
    nests items (0 = top level). The printed marker is not stored: the reader
    renders native <ul>/<ol> markers.
    """
    ordered: bool
    list_id: int = Field(ge=0)
    depth: int = Field(default=0, ge=0, le=8)


class CodexBlock(BaseModel):
    """A block of content in a codex.

    The optional fields below are only meaningful for some block types and are
    omitted from serialized output when unset, so text-only manifests stay
    compact and unchanged.
    """
    id: BlockId = Field(default_factory=new_block_id)
    type: CodexBlockType
    content: str
    page: int = 1
    style: CodexStyle = Field(default_factory=CodexStyle)
    bbox: CodexBBox
    # Heading blocks: explicit level overriding the one implied by `type`.
    level: Optional[Literal[1, 2, 3, 4, 5, 6]] = Field(default=None, exclude_if=_is_none)
    # Image blocks: image URL/path, alt text and width/height ratio.
    src: Optional[str] = Field(default=None, exclude_if=_is_none)
    alt: Optional[str] = Field(default=None, exclude_if=_is_none)
    aspect_ratio: Optional[float] = Field(default=None, gt=0, exclude_if=_is_none)
    # Widget blocks: free-form widget configuration (e.g. widget_type, video_id).
    properties: Optional[dict[str, Any]] = Field(default=None, exclude_if=_is_none)
    # List item blocks (`li`): list membership and nesting depth.
    # Declared last on purpose: the field name shadows the builtin `list` in the class body.
    list: Optional[CodexListInfo] = Field(default=None, exclude_if=_is_none)


class CodexSEO(BaseModel):
    """Crawler-specific metadata for SEO optimization."""
    title: Optional[str] = None
    description: Optional[str] = None
    keywords: list[str] = Field(default_factory=list)
    canonical_url: Optional[str] = None
    og_image: Optional[str] = None


class CodexChapter(BaseModel):
    """Represents a chapter in the table of contents."""
    title: str
    page: int


class CodexMeta(BaseModel):
    """Metadata for a codex document."""
    title: str
    author: str
    description: Optional[str] = None
    base_size: float
    chapters: list[CodexChapter] = Field(default_factory=list)
    seo: CodexSEO = Field(default_factory=CodexSEO)
    # Problems found while parsing, as "code: message" strings (same format as the
    # v2 pipeline's ir.Document.warnings, e.g. "no_text_layer: ..."). Omitted when empty.
    warnings: list[str] = Field(default_factory=list, exclude_if=_is_empty)


class BlockMap(Mapping[str, CodexBlock]):
    """
    Read-only, always-current ``{block.id: block}`` view over a manifest's blocks.

    Lookups are O(1) via a cached id -> index table stored on the manifest. Every
    hit is verified against the live ``blocks`` list (the block at the cached index
    must still carry the requested id), so appending, inserting, removing or
    replacing blocks -- or reassigning ``manifest.blocks`` -- can never return a
    stale block: a failed check rebuilds the index once (O(n)) and retries.
    Lookups of ids that are absent therefore cost O(n) each.
    If several blocks share an id, the last one wins (same as a dict comprehension).
    """

    __slots__ = ("_manifest",)

    def __init__(self, manifest: "CodexManifest") -> None:
        self._manifest = manifest

    def __getitem__(self, block_id: str) -> CodexBlock:
        block_id = _uuid_to_str(block_id)
        manifest = self._manifest
        block = manifest._lookup_cached(block_id)
        if block is None:
            manifest._rebuild_block_index()
            block = manifest._lookup_cached(block_id)
            if block is None:
                raise KeyError(block_id)
        return block

    def __iter__(self) -> Iterator[str]:
        return iter(self._manifest._rebuild_block_index())

    def __len__(self) -> int:
        return len(self._manifest._rebuild_block_index())

    def __repr__(self) -> str:
        return f"BlockMap({len(self)} blocks)"


class CodexManifest(BaseModel):
    """The root container for a codex document."""
    version: str = Field(default_factory=lambda: __import__("codex_engine").__version__)
    meta: CodexMeta
    blocks: list[CodexBlock] = Field(default_factory=list)
    assets: dict = Field(default_factory=dict)

    # Runtime-only lookup cache: private attrs are never serialized or in the schema.
    _block_index: dict[str, int] = PrivateAttr(default_factory=dict)

    @property
    def block_map(self) -> BlockMap:
        """
        O(1) mapping of block id -> block for lookups during synthesis.

        Not a field: it is excluded from model_dump / JSON output and the JSON
        schema. The view stays correct when ``blocks`` changes (see BlockMap).
        """
        return BlockMap(self)

    def _lookup_cached(self, block_id: str) -> Optional[CodexBlock]:
        index = self._block_index.get(block_id)
        if index is not None and index < len(self.blocks):
            block = self.blocks[index]
            if block.id == block_id:
                return block
        return None

    def _rebuild_block_index(self) -> dict[str, int]:
        # Assign a fresh dict (never mutate) so model_copy() siblings don't share state.
        self._block_index = {block.id: i for i, block in enumerate(self.blocks)}
        return self._block_index

    def to_json(self) -> str:
        """Serialize the manifest to a JSON string."""
        return self.model_dump_json()
