from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .normalize import canon_mark

BBox = tuple[float, float, float, float]


class Source(StrEnum):
    rule = "rule"
    ocr = "ocr"
    llm = "llm"
    manual = "manual"


class Severity(StrEnum):
    info = "info"
    warning = "warning"
    error = "error"


class TableKind(StrEnum):
    spec_concrete = "spec_concrete"
    spec_rebar = "spec_rebar"
    spec_coupler = "spec_coupler"
    spec_embedded = "spec_embedded"
    spec_anchor = "spec_anchor"
    spec_assembly = "spec_assembly"
    spec_aux = "spec_aux"
    spec_metal = "spec_metal"
    spec_network = "spec_network"
    work_quantities = "work_quantities"
    vrs = "vrs"
    vrs_opening = "vrs_opening"
    details = "details"


class Group(StrEnum):
    details = "Детали"
    assembly = "Сборочные единицы"
    products = "Изделия арматурные"
    monolith = "Монолитные конструкции"
    materials = "Материалы"
    none = ""


class Provenance(BaseModel):
    page: int
    bbox: BBox | None = None
    source: Source = Source.rule
    confidence: float = Field(default=1.0, ge=0, le=1)
    raw: str | None = None


class Stamp(BaseModel):
    cipher: str
    cipher_norm: str
    stage: Literal["Р", "П", "РД"] = "Р"
    sheet_no: int
    sheet_label: str | None = None
    sheets_total: int | None = None
    title: str
    object_name: str | None = None
    section: str | None = None
    elevation: Decimal | None = None
    zero_abs: Decimal | None = None
    revision: str = "00"
    issued_date: str | None = None
    designer_org: str | None = None
    developed_by: str | None = None
    checked_by: str | None = None
    norm_control: str | None = None
    format_label: str | None = None
    prov: Provenance


class SpecRow(BaseModel):
    group: Group = Group.none
    pos: str = Field(min_length=1)
    designation: str | None = None
    name: str
    steel_class: str | None = None
    diameter_mm: int | None = Field(default=None, gt=0)
    length_mm: int | None = Field(default=None, gt=0)
    length_is_total: bool = False
    length_variable: bool = False
    qty: Decimal | None = None
    assembly_count: int | None = Field(default=None, gt=0, le=9999)
    assembly_count_required: bool = False
    unit: str | None = None
    mass_unit_kg: Decimal | None = None
    mass_total_kg: Decimal | None = None
    concrete_class: str | None = None
    concrete_grade: str | None = None
    volume_m3: Decimal | None = None
    # volume_m3 remains the value printed in the source, not an inferred total.
    volume_basis: Literal["per_unit", "total"] | None = None
    volume_unit_m3: Decimal | None = None
    volume_total_m3: Decimal | None = None
    volume_basis_reason: str | None = Field(default=None, max_length=300)
    volume_needs_basis: bool = False
    section_mm: tuple[int, int] | None = None
    plate_thickness_mm: int | None = None
    note: str | None = None
    parent_pos: str | None = None
    element_mark: str | None = None
    steel_class_raw: str | None = None
    uncertain: bool = False
    prov: Provenance
    verified: bool = False

    @field_validator("pos")
    @classmethod
    def _canon(cls, v: str) -> str:
        value = canon_mark(v)
        if not value:
            raise ValueError("Марка не может быть пустой")
        return value


class VrsRow(BaseModel):
    element_mark: str
    steel_class: str
    diameter_mm: int | None = None
    mass_kg: Decimal
    scope: Literal["main", "opening"] = "main"
    is_subtotal: bool = False
    declared_total: Decimal | None = None
    subtotal_label: str | None = None
    steel_class_raw: str | None = None
    prov: Provenance


class DetailSketch(BaseModel):
    pos: str
    variant_idx: int = 0
    params: dict[str, str]
    variable: bool = False
    sketch_bbox: BBox | None = None
    prov: Provenance


class Placement(BaseModel):
    pos: str
    length_min_mm: int | None = None
    length_max_mm: int | None = None
    spacing_mm: int | None = None
    zone: str | None = None
    prov: Provenance


class Table(BaseModel):
    kind: TableKind
    title_raw: str
    title_elevation: Decimal | None = None
    rows: list[SpecRow] = Field(default_factory=list)
    vrs: list[VrsRow] = Field(default_factory=list)
    details: list[DetailSketch] = Field(default_factory=list)
    prov: Provenance


class Sheet(BaseModel):
    sheet_no: int
    page_index: int
    width_pt: float
    height_pt: float
    stamp: Stamp
    tables: list[Table] = Field(default_factory=list)
    placements: list[Placement] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    refs: list[str] = Field(default_factory=list)


class Issue(BaseModel):
    code: str
    severity: Severity
    message: str
    sheet_no: int | None = None
    pos: str | None = None
    payload: dict = Field(default_factory=dict)


class Document(BaseModel):
    file_sha256: str
    filename: str
    cipher_norm: str
    revision: str
    sheets: list[Sheet] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
