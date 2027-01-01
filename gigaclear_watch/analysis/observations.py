"""Structural check links and the validation shared by archive reports."""

from dataclasses import dataclass

SUCCESSFUL_CHECKS = {"new", "changed", "unchanged"}


@dataclass(frozen=True)
class StructuralLink:
    check_id: int
    snapshot_id: int
    check_exists: bool
    check_url: str | None
    check_status: str | None
    check_digest: str | None
    snapshot_exists: bool
    snapshot_url: str | None
    changed: int | None

    def problems(self):
        if not self.check_exists:
            yield (
                "structural_observation_missing_check",
                f"Structural observation {self.check_id} has no source check.",
            )
        if not self.snapshot_exists:
            yield (
                "structural_observation_missing_snapshot",
                f"Structural observation {self.check_id} references missing snapshot {self.snapshot_id}.",
            )
        if not (self.check_exists and self.snapshot_exists):
            return
        if (
            not isinstance(self.check_url, str)
            or not self.check_url
            or self.check_url != self.snapshot_url
        ):
            yield (
                "structural_observation_url_mismatch",
                (
                    f"Structural observation {self.check_id} links check URL {self.check_url!r} "
                    f"to snapshot URL {self.snapshot_url!r}."
                ),
            )
        if self.check_status not in SUCCESSFUL_CHECKS or self.check_digest is None:
            yield (
                "structural_observation_unsuccessful_check",
                (
                    f"Structural observation {self.check_id} is linked to unsuccessful check status "
                    f"{self.check_status!r}."
                ),
            )


def structural_links(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(structural_checks)")}
    changed = "sc.changed" if "changed" in columns else "NULL"
    return (
        StructuralLink(*row)
        for row in db.execute(
            f"""
            SELECT sc.check_id,sc.snapshot_id,c.id IS NOT NULL,c.url,c.status,c.digest,
                s.id IS NOT NULL,s.url,{changed} FROM structural_checks sc
            LEFT JOIN checks c ON c.id=sc.check_id
            LEFT JOIN structural_snapshots s ON s.id=sc.snapshot_id
            ORDER BY sc.check_id,sc.snapshot_id
            """
        )
    )
