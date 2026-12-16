function configureTracker() {
  const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
  if (!spreadsheet) throw new Error('Run this from the Apps Script project bound to your tracker sheet.');
  PropertiesService.getScriptProperties().setProperty('TRACKER_SHEET_ID', spreadsheet.getId());
}

function trackerSheet_() {
  const id = PropertiesService.getScriptProperties().getProperty('TRACKER_SHEET_ID');
  if (!id) throw new Error('Run configureTracker once from the Apps Script editor.');
  return SpreadsheetApp.openById(id);
}

function doGet() {
  return HtmlService.createHtmlOutputFromFile('Index')
    .setTitle('iNaturalist Observation Map')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

function getMapData() {
  const spreadsheet = trackerSheet_();
  const data = spreadsheet.getSheetByName('Tracker Map Data');
  const notes = spreadsheet.getSheetByName('Tracker Notes');
  if (!data || !notes) throw new Error('Run the tracker refresh to create the map and notes tabs.');
  const noteById = new Map(notes.getDataRange().getValues().slice(1)
    .map(row => [String(row[0]), String(row[1])]));
  return data.getDataRange().getValues().slice(1)
    .filter(row => row[0] && row[7] !== '' && row[8] !== '')
    .map(row => ({
      id: String(row[0]), name: row[3] || row[2] || 'Unidentified observation', scientific: row[2],
      group: row[4], date: row[5] instanceof Date ? row[5].toISOString().slice(0, 10) : row[5], place: row[6], lat: Number(row[7]), lon: Number(row[8]),
      url: row[9], photo: row[10], quality: row[11], note: noteById.get(String(row[0])) || '',
    }));
}

function saveNote(id, note) {
  if (typeof id !== 'string' || !/^\d+$/.test(id) ||
      typeof note !== 'string' || note.length > 10000) {
    throw new Error('Enter a note of up to 10,000 characters.');
  }
  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const spreadsheet = trackerSheet_();
    const data = spreadsheet.getSheetByName('Tracker Map Data');
    const notes = spreadsheet.getSheetByName('Tracker Notes');
    const observationIds = data.getRange(1, 1, data.getLastRow(), 1);
    if (!observationIds.createTextFinder(id).matchEntireCell(true).findNext()) {
      throw new Error('This observation is no longer in the tracker. Reload the map.');
    }
    const existing = notes.getRange(1, 1, notes.getLastRow(), 1)
      .createTextFinder(id).matchEntireCell(true).findNext();
    const row = existing ? existing.getRow() : notes.getLastRow() + 1;
    if (row > notes.getMaxRows()) notes.insertRowsAfter(notes.getMaxRows(), 100);
    notes.getRange(row, 1, 1, 3).setValues([[id, note ? "'" + note : '', new Date().toISOString()]]);
    SpreadsheetApp.flush();
    return true;
  } finally {
    lock.releaseLock();
  }
}


