"""Local device-page settings for each i7 oven."""

from dataclasses import dataclass, field

from .device import JsonObject, Reading
from .i7 import ADJUST_STATES, EXPECTED_ACTIVE_SETTINGS, ActiveSettings, active_settings
from .oven import Program


@dataclass(slots=True)
class I7Settings:
    """Stage one program for startup and separate edits for the live program."""

    program: Program | None = None
    start_values: dict[str, int] = field(default_factory=dict)
    active: ActiveSettings | None = None
    active_edits: dict[str, int] = field(default_factory=dict)
    recipe_page: int = 1
    recipe_options: dict[str, str] = field(default_factory=dict)
    recipe_option: str | None = None
    loading_recipes: bool = False

    def select_program(self, program: Program) -> None:
        """Set the program defaults only when the selection changes."""
        if program != self.program:
            self.program = program
            self.start_values = dict.fromkeys(program.zones, program.temperature)
            self.start_values["duration"] = program.duration

    def observe(self, reading: Reading | None) -> None:
        """Discard edits when the oven's program or setpoints change."""
        active = active_settings(reading)
        if active != self.active:
            self.active = active
            self.active_edits.clear()

    def value(self, key: str) -> int | None:
        if self.active is not None:
            if key == "duration" and self.active.status in ADJUST_STATES:
                # Work time is the original total, not the remaining time.
                return self.active_edits.get(key)
            return self.active_edits.get(key, self.active.values.get(key))
        return self.start_values.get(key)

    def set_value(self, key: str, value: int) -> None:
        values = self.active_edits if self.active is not None else self.start_values
        values[key] = value

    def parameters(self, action: str) -> JsonObject | None:
        """Return the explicit action fields for the current draft and state."""
        if action == "start_recipe":
            if not self.loading_recipes and self.recipe_option is not None:
                return {"recipe_id": self.recipe_options[self.recipe_option]}
            return None
        if action == "start_oven_program":
            if self.program is not None:
                return {"program": self.program.key, **self.start_values}
            return None
        if self.active is None:
            return None
        program = self.active.program
        duration = self.value("duration")
        if duration is None or not program.duration_valid(duration):
            return None
        for zone in program.zones:
            if (value := self.value(zone)) is None or not program.temperature_valid(
                value
            ):
                return None
        return {
            "duration": duration,
            **self.active_edits,
            EXPECTED_ACTIVE_SETTINGS: self.active,
        }

    def set_recipe_page(self, page: int) -> None:
        if page != self.recipe_page:
            self.recipe_page = page
            self.recipe_options.clear()
            self.recipe_option = None

    def load_recipes(self, programs: list[JsonObject]) -> None:
        self.recipe_options = {
            f"{row['name']} ({row['id']})" if row["name"] else row["id"]: row["id"]
            for row in programs
        }
        self.recipe_option = None
