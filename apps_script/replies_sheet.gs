// Pigeon agent -> "Pigeon replies - Lakshya + Thea LinkedIn" sheet.
// Setup (once): in the sheet, Extensions > Apps Script, paste this file, set SECRET below,
// then Deploy > New deployment > Web app > Execute as: Me, Who has access: Anyone > Deploy.
// Copy the web app URL into the agent config: "sheet": {"url": "...", "secret": "..."}.

const SECRET = 'CHANGE_ME';
const TAB = 'Untitled';
// Columns: A Account, B Founder, C Company, D Website, E ICP, F Latest from them, G Next step, H Yes / No
const COL = { account: 1, founder: 2, company: 3, website: 4, icp: 5, latest: 6, next: 7, yes: 8 };

function norm_(s) {
  return String(s || '').toLowerCase().replace(/^(dr|mr|mrs|ms|ca|er)\.?\s+/, '').replace(/[^a-z0-9À-ɏ ]/g, '').replace(/\s+/g, ' ').trim();
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const d = JSON.parse(e.postData.contents || '{}');
    if (d.secret !== SECRET) return out_({ ok: false, error: 'bad secret' });
    if (!d.founder) return out_({ ok: false, error: 'no founder' });
    const sh = SpreadsheetApp.getActive().getSheetByName(TAB) || SpreadsheetApp.getActive().getSheets()[0];
    const last = sh.getLastRow();
    const names = last > 1 ? sh.getRange(2, COL.founder, last - 1, 1).getValues() : [];
    const key = norm_(d.founder);
    let row = -1;
    for (let i = names.length - 1; i >= 0; i--) {  // newest match wins
      if (norm_(names[i][0]) === key) { row = i + 2; break; }
    }
    if (row === -1) {
      row = last + 1;
      sh.getRange(row, 1, 1, 8).setValues([[d.account || '', d.founder, d.company || '', d.website || '', d.icp || '', d.latest || '', d.next || '', d.yes || '']]);
      return out_({ ok: true, row: row, added: true });
    }
    // existing row: always refresh latest / next; fill the other columns only where they are empty or "Not found"
    if (d.latest) sh.getRange(row, COL.latest).setValue(d.latest);
    if (d.next) sh.getRange(row, COL.next).setValue(d.next);
    ['account', 'company', 'website', 'icp', 'yes'].forEach(function (k) {
      if (!d[k]) return;
      const cell = sh.getRange(row, COL[k]);
      const v = String(cell.getValue() || '').trim();
      if (!v || /^not (found|given)$/i.test(v)) cell.setValue(d[k]);
    });
    return out_({ ok: true, row: row, added: false });
  } catch (err) {
    return out_({ ok: false, error: String(err) });
  } finally {
    lock.releaseLock();
  }
}

function out_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
