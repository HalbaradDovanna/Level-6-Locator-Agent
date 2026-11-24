"""Google Sheets sync. Rebuilds an 'Overview' tab and a 'Log' tab from the database."""
import json
import logging

import gspread

log = logging.getLogger(__name__)

OVERVIEW_HEADER = ["Character", "Corp", "Alliance", "Class", "System", "Station",
                   "Constellation", "Region", "Last Seen (UTC)", "Posted By", "Sightings"]
CAPITALS_HEADER = ["Class", "Character", "Corp", "Alliance", "System", "Station",
                   "Constellation", "Region", "Last Seen (UTC)", "Tagged By"]
LOG_HEADER = ["Last Seen (UTC)", "Character", "Corp", "Alliance", "System", "Station",
              "Constellation", "Region", "Agent", "Posted By"]


class SheetSync:
    def __init__(self, creds_json: str | None, sheet_id: str | None):
        self._creds = creds_json
        self.sheet_id = sheet_id
        self._gc = None

    @property
    def enabled(self) -> bool:
        return bool(self._creds and self.sheet_id)

    @property
    def url(self) -> str | None:
        if not self.sheet_id:
            return None
        return f"https://docs.google.com/spreadsheets/d/{self.sheet_id}"

    def _client(self):
        if self._gc is None:
            self._gc = gspread.service_account_from_dict(json.loads(self._creds))
        return self._gc

    @staticmethod
    def _worksheet(spreadsheet, title: str, cols: int):
        try:
            return spreadsheet.worksheet(title)
        except gspread.WorksheetNotFound:
            return spreadsheet.add_worksheet(title=title, rows=1000, cols=cols)

    def sync(self, overview_rows: list[list], log_rows: list[list],
             capital_rows: list[list]) -> None:
        """Blocking; run in a thread."""
        spreadsheet = self._client().open_by_key(self.sheet_id)
        for title, header, rows in (
            ("Overview", OVERVIEW_HEADER, overview_rows),
            ("Capitals", CAPITALS_HEADER, capital_rows),
            ("Log", LOG_HEADER, log_rows),
        ):
            ws = self._worksheet(spreadsheet, title, len(header))
            data = [header] + rows
            ws.clear()
            ws.resize(rows=max(len(data), 2), cols=len(header))
            ws.update(values=data, range_name="A1", value_input_option="RAW")
            ws.freeze(rows=1)
        log.info("Sheet synced: %d characters, %d log rows", len(overview_rows), len(log_rows))
