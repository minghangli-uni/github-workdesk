'use strict';

const timeZoneClocks = new Map();
const chinaStandardTimeZone = 'Asia/Shanghai';
let timeZoneCatalog;
let timeZonePickerKey;

function canonicalWorkspaceZone(zone) {
  return zone === 'Asia/Harbin' ? chinaStandardTimeZone : zone;
}

function workspaceTimeZoneLabel(zone, settings) {
  if (settings?.workspace_timezone_location && canonicalWorkspaceZone(settings.workspace_timezone) === zone) {
    return settings.workspace_timezone_location;
  }
  return zone === chinaStandardTimeZone ? 'Asia/Harbin' : zone;
}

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
  const chosen = canonicalWorkspaceZone(settings?.workspace_timezone);
  if (chosen) {
    try {
      timeZoneClock(chosen);
      return chosen;
    } catch (_) { /* A browser with older time zone data uses its local zone. */ }
  }
  return canonicalWorkspaceZone(Intl.DateTimeFormat().resolvedOptions().timeZone) || 'UTC';
}

function workspaceTimeParts(value, zone) {
  if (value == null || value === '') return null;
  const date = new Date(value);
  if (!Number.isFinite(+date)) return null;
  const parts = Object.fromEntries(timeZoneClock(zone).formatToParts(date).map(({type,value}) => [type,value]));
  return {day:`${parts.year}-${parts.month}-${parts.day}`, time:`${parts.hour}:${parts.minute}:${parts.second}`};
}

function workspaceZoneCatalog() {
  if (!timeZoneCatalog) {
    const order = new Intl.Collator('en', {sensitivity:'base'});
    timeZoneCatalog = Object.entries(WORKSPACE_ZONE_CITIES).map(([region, countries]) => {
      const cities = countries.flatMap(([country, locations]) => locations.map(([city, zone]) => {
        const label = `${country} / ${city}`;
        const primary = zone === chinaStandardTimeZone ? 'Harbin' : zone.split('/').at(-1).replaceAll('_', ' ');
        return {zone,label,location:label,value:city === primary ? zone : zone + '|' + label};
      }));
      return {region, cities:cities.sort((a,b) => order.compare(a.label, b.label))};
    });
  }
  return timeZoneCatalog;
}

function findWorkspaceCity(catalog, zone, location) {
  const cities = catalog.flatMap(group => group.cities).filter(city => city.zone === zone);
  return cities.find(city => city.location === location) || cities.find(city => city.value === zone) || cities[0];
}

function zoneSearchText(value) {
  return value.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '');
}

function renderTimeZoneSettings(data) {
  const select = $('workspace-time-zone');
  const search = $('workspace-time-zone-search').value;
  const local = workspaceTimeZone();
  const {settings} = data;
  const zone = canonicalWorkspaceZone(settings.workspace_timezone) || '';
  const location = settings.workspace_timezone_location || '';
  const key = JSON.stringify([local, zone, location, search]);
  const catalog = workspaceZoneCatalog();
  const utc = {label:'UTC',value:'UTC',zone:'UTC'};
  const chosen = !zone ? null : zone === 'UTC' ? utc : findWorkspaceCity(catalog, zone, location)
    || {label:workspaceTimeZoneLabel(zone, settings), value:zone, zone};

  if (timeZonePickerKey !== key) {
    timeZonePickerKey = key;
    const words = zoneSearchText(search).split(/[\s/]+/).filter(Boolean);
    const localCity = findWorkspaceCity(catalog, local);
    const option = item => {
      const node = new Option(item.label, item.value);
      node.dataset.location = item.location || '';
      return node;
    };
    let count = 0;
    let includesChosen = chosen === utc;
    const groups = [];
    for (const {region, cities} of catalog) {
      const matches = cities.filter(city =>
        words.every(word => zoneSearchText(city.label + ' ' + city.zone.replaceAll('_', ' ')).includes(word)));
      if (!matches.length) continue;
      count += matches.length;
      includesChosen ||= matches.includes(chosen);
      const group = document.createElement('optgroup');
      group.label = region;
      group.append(...matches.map(option));
      groups.push(group);
    }
    const localLabel = localCity?.label || workspaceTimeZoneLabel(local);
    const pinned = chosen && !includesChosen ? [option(chosen)] : [];
    select.replaceChildren(new Option(`Local time (${localLabel})`, ''), option(utc), ...pinned, ...groups);
    const results = $('workspace-time-zone-results');
    results.hidden = !words.length;
    results.textContent = count ? `${count} matching ${count === 1 ? 'city' : 'cities'}` : 'No matching cities.';
  }
  select.value = chosen?.value || '';
}

function bindTimeZoneSettings() {
  $('workspace-time-zone-search').oninput = () => renderTimeZoneSettings(state.data);
  $('workspace-time-zone').onchange = async event => {
    const select = event.target;
    const search = $('workspace-time-zone-search');
    const zone = select.value.split('|')[0];
    const location = select.selectedOptions[0]?.dataset.location || '';
    select.disabled = search.disabled = true;
    try {
      if (zone) timeZoneClock(zone);
      await request('/api/settings', {method:'POST',
        body:JSON.stringify({workspace_timezone:zone, workspace_timezone_location:location})});
      search.value = '';
      await refresh(true);
      toast('Time zone saved');
    } catch (error) {
      renderTimeZoneSettings(state.data);
      toast(error instanceof RangeError ? 'This browser does not have time-zone rules for that city.' : error.message, true);
    } finally {
      select.disabled = search.disabled = false;
    }
  };
}
