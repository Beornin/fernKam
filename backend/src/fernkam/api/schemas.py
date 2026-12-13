from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class TagOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    path: str
    parent_id: Optional[int]
    is_person: bool
    is_fact: bool = False
    children: list["TagOut"] = []


class CameraOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    make: Optional[str]
    model: Optional[str]


class LensOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    make: Optional[str]
    model: Optional[str]


class FaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    photo_id: int
    person_tag_id: Optional[int]
    person_name: Optional[str] = None
    x: Optional[int]
    y: Optional[int]
    w: Optional[int]
    h: Optional[int]
    status: str
    region_name: Optional[str]
    score: Optional[float] = None  # similarity score (suggested) or det score (new)


class FaceUpdate(BaseModel):
    person_tag_id: Optional[int] = None
    status: Optional[str] = None
    region_name: Optional[str] = None


class BatchDetectResult(BaseModel):
    processed: int
    faces_found: int
    suggested: int
    errors: int
    details: list[dict] = []


class PhotoSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    filename: str
    album_path: str
    taken_at: Optional[datetime]
    rating: int
    color_label: int
    media_type: str
    width: Optional[int]
    height: Optional[int]
    file_size: Optional[int] = None
    duration_secs: Optional[float] = None


class PhotoDetail(PhotoSummary):
    sha256: Optional[str]
    modified_at: Optional[datetime]
    imported_at: datetime
    title: Optional[str]
    caption: Optional[str]
    latitude: Optional[float]
    longitude: Optional[float]
    altitude: Optional[float]
    country_code: Optional[str] = None
    state: Optional[str] = None
    city: Optional[str] = None
    county: Optional[str] = None
    orientation: Optional[int]
    exif: Optional[dict[str, Any]]
    research: Optional[dict[str, Any]] = None   # research words + Darwin Core (Portfolio keywords and tags)
    # Its species tags' GBIF facts: [{tag, taxon_key, iucn, introduced}] (species_status, tag_species).
    gbif: list[dict[str, Any]] = []
    camera: Optional[CameraOut]
    lens: Optional[LensOut]
    tags: list[TagOut] = []
    # Tags not yet approved on the Tag Review page (read from a file etc.).
    unverified_tag_ids: list[int] = []
    faces: list[FaceOut] = []


class PhotoUpdate(BaseModel):
    rating: Optional[int] = None
    color_label: Optional[int] = None
    title: Optional[str] = None
    caption: Optional[str] = None
    taken_at: Optional[datetime] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class AlbumNode(BaseModel):
    name: str
    path: str
    photo_count: int
    children: list["AlbumNode"] = []


class PhotoPage(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[PhotoSummary]
    next_cursor: Optional[str] = None


class PersonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    tag_id: Optional[int]
    face_count: int = 0
