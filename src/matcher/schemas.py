"""Donation and Agency models.

Donation holds logistics fields only. No donor names, phone numbers, or emails,
by design (see CLAUDE.md).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

FoodCategory = Literal["produce", "protein", "dairy", "shelf_stable", "mixed"]
Condition = Literal["good", "soft", "damaged"]
Weekday = Literal["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

WEEKDAYS: tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
FOOD_CATEGORIES: tuple[str, ...] = ("produce", "protein", "dairy", "shelf_stable", "mixed")


class Donation(BaseModel):
    location_zip: str = Field(pattern=r"^\d{5}$")
    food_category: FoodCategory
    perishable: bool
    shelf_life_days: int = Field(ge=0)
    quantity_lbs: float = Field(gt=0)
    pallets: int = Field(ge=0)
    condition: Condition = "good"
    has_inspection_report: bool = False
    requires_54ft_trailer: bool = False
    donor_has_liftgate: bool = False
    donor_can_deliver: bool = False
    available_date: date
    reason_for_donation: str | None = None
    notes: str | None = None


class Agency(BaseModel):
    agency_id: str
    name: str
    county: str
    zip: str = Field(pattern=r"^\d{5}$")
    days_open: list[Weekday]
    distribution_days: list[Weekday]
    has_truck: bool
    has_loading_dock: bool
    has_liftgate: bool
    refrigerated_storage_pallets: int = Field(ge=0)
    dry_storage_pallets: int = Field(ge=0)
    people_served_per_distribution: int = Field(ge=0)
    volunteers: int = Field(ge=0)
    last_fbsj_delivery_date: date | None = None
    deliveries_per_month: int = Field(ge=0, default=0)
    accepts_categories: list[FoodCategory] = []
    declines_categories: list[FoodCategory] = []
    strategic_priority_area: bool = False

    @field_validator(
        "days_open", "distribution_days", "accepts_categories", "declines_categories",
        mode="before",
    )
    @classmethod
    def _split_list(cls, v):
        # CSVs store lists as "Mon;Wed;Fri". Empty cells arrive as "" or NaN.
        if v is None or (isinstance(v, float) and v != v):
            return []
        if isinstance(v, str):
            return [p.strip() for p in v.split(";") if p.strip()]
        return v

    @field_validator("last_fbsj_delivery_date", mode="before")
    @classmethod
    def _blank_date(cls, v):
        if v is None or v == "" or (isinstance(v, float) and v != v):
            return None
        return v
