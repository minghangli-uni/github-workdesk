'use strict';

const timeZoneClocks = new Map();

function timeZoneClock(zone) {
  if (!timeZoneClocks.has(zone)) {
    timeZoneClocks.set(zone, new Intl.DateTimeFormat('en-AU', {
      timeZone:zone, year:'numeric', month:'2-digit', day:'2-digit',
      hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23',
    }));
  }
  return timeZoneClocks.get(zone);
}

function workspaceTimeZone(settings) {
  const chosen = settings?.workspace_timezone;
  if (chosen) {
    try {
      timeZoneClock(chosen);
      return chosen;
    } catch (_) { /* A browser with older time zone data uses its local zone. */ }
  }
  return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
}

function workspaceTimeParts(value, zone) {
  if (value == null || value === '') return null;
  const date = new Date(value);
  if (!Number.isFinite(+date)) return null;
  const parts = Object.fromEntries(timeZoneClock(zone).formatToParts(date).map(({type,value}) => [type,value]));
  return {day:`${parts.year}-${parts.month}-${parts.day}`, time:`${parts.hour}:${parts.minute}:${parts.second}`};
}

function renderTimeZoneSettings(data) {
  const select = $('workspace-time-zone');
  const local = workspaceTimeZone();
  const chosen = data.settings.workspace_timezone || '';
  const catalog = Intl.supportedValuesOf?.('timeZone') ||
    ['Australia/Brisbane','Australia/Melbourne','Australia/Perth','Australia/Sydney','Europe/London','America/New_York','America/Los_Angeles','Asia/Singapore'];
  if (!select.options.length || select.options[0].text !== `Local time (${local})` ||
      (chosen && !Array.from(select.options).some(option => option.value === chosen))) {
    const zones = [...new Set(['UTC',local,...catalog,...(chosen ? [chosen] : [])])].sort();
    select.replaceChildren(new Option(`Local time (${local})`, ''), ...zones.map(zone => new Option(zone, zone)));
  }
  select.value = chosen;
}

function bindTimeZoneSettings() {
  $('workspace-time-zone').onchange = async event => {
    const zone = event.target.value;
    event.target.disabled = true;
    try {
      await request('/api/settings', {method:'POST', body:JSON.stringify({workspace_timezone:zone})});
      await refresh(true);
      toast('Time zone saved');
    } catch (error) {
      renderTimeZoneSettings(state.data);
      toast(error.message, true);
    } finally {
      event.target.disabled = false;
    }
  };
}
