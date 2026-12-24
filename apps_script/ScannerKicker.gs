// ============================================================================
// OPTIONAL backup timer for the options screener — not needed for normal use.
//
// The all-day scanning runs inside GitHub itself (.github/workflows/session.yml),
// with several start times so a late GitHub timer doesn't matter. Install this only
// if you ever see a whole morning with no scans: every 30 minutes during market
// hours it asks GitHub to (re)start the session (a duplicate just waits in the
// queue), and it starts the daily close job once after 15:45 IST.
//
// Setup (once, in a new Apps Script project at script.google.com):
//   1. GitHub → Settings → Developer settings → Personal access tokens →
//      Fine-grained tokens → Generate new token.
//      Repository access: Only select repositories → options-screener.
//      Permissions → Repository permissions → Actions: Read and write.
//   2. Here: Project Settings (gear icon) → Script properties → Add property
//      GITHUB_TOKEN = the token.
//   3. Paste this file, save, run installScannerSchedule() once and allow access.
// (If you already use the NEPSE screener's token, you can widen that token to
//  include options-screener instead of making a new one.)
// ============================================================================
const OPT = {
  REPO: 'grgsuman23/options-screener',
  TZ: 'Asia/Kolkata',
  OPEN: '08:50',          // first start; the session then waits for the 09:15 open, so 09:20 is never missed
  CLOSE: '15:31',
  DAILY_FROM: '15:45',
  DAILY_UNTIL: '20:00',
};

function kickOptionsScanner() {
  const now = new Date();
  const dow = Number(Utilities.formatDate(now, OPT.TZ, 'u'));   // 1 = Mon … 7 = Sun
  if (dow > 5) return;
  const hm = Utilities.formatDate(now, OPT.TZ, 'HH:mm');
  const today = Utilities.formatDate(now, OPT.TZ, 'yyyy-MM-dd');
  const props = PropertiesService.getScriptProperties();
  const mins = t => Number(t.slice(0, 2)) * 60 + Number(t.slice(3));
  if (hm >= OPT.OPEN && hm <= OPT.CLOSE && (mins(hm) - mins(OPT.OPEN)) % 30 < 5) {   // 08:50, 09:20, 09:50 …
    dispatchOpt_('session.yml');
  } else if (hm >= OPT.DAILY_FROM && hm <= OPT.DAILY_UNTIL && props.getProperty('OPT_DAILY_DONE') !== today) {
    if (dispatchOpt_('daily.yml')) props.setProperty('OPT_DAILY_DONE', today);
  }
}

function installScannerSchedule() {
  ScriptApp.getProjectTriggers()
    .filter(t => t.getHandlerFunction() === 'kickOptionsScanner')
    .forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('kickOptionsScanner').timeBased().everyMinutes(5).create();
  if (!PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN')) {
    throw new Error('Schedule installed, but GITHUB_TOKEN is not set yet: add it under Project Settings → Script properties.');
  }
  Logger.log('Options scanner schedule installed: every 5 minutes, ' + OPT.OPEN + '–' + OPT.CLOSE + ' IST, daily job after ' + OPT.DAILY_FROM + ' IST.');
}

function runScanNow() { dispatchOpt_('scan.yml'); }
function startSessionNow() { dispatchOpt_('session.yml'); }

function dispatchOpt_(workflow) {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) { Logger.log('GITHUB_TOKEN not set'); return false; }
  const res = UrlFetchApp.fetch('https://api.github.com/repos/' + OPT.REPO + '/actions/workflows/' + workflow + '/dispatches', {
    method: 'post',
    contentType: 'application/json',
    headers: { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28' },
    payload: JSON.stringify({ ref: 'main' }),
    muteHttpExceptions: true,
  });
  const ok = res.getResponseCode() === 204;
  Logger.log(workflow + ': ' + (ok ? 'started' : 'failed ' + res.getResponseCode() + ' ' + res.getContentText().slice(0, 200)));
  return ok;
}
