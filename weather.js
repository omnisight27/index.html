// Local weather for the person viewing the page.
// Uses browser location when allowed; falls back to Boynton Beach, FL.
(function () {
  'use strict';

  var FALLBACK = { lat: 26.5253, lon: -80.0664, label: 'Boynton Beach, FL' };
  var CODES = {0:'Clear',1:'Mostly clear',2:'Partly cloudy',3:'Overcast',45:'Fog',48:'Fog',
    51:'Light drizzle',53:'Drizzle',55:'Heavy drizzle',61:'Light rain',63:'Rain',65:'Heavy rain',
    71:'Light snow',73:'Snow',75:'Heavy snow',80:'Showers',81:'Showers',82:'Violent showers',
    95:'Thunderstorm',96:'Storm + hail',99:'Storm + hail'};

  function setPlace(label) {
    var el = document.getElementById('weather-place');
    if (el) el.textContent = label;
  }

  function renderWeather(place) {
    var wxEl = document.getElementById('weather-now');
    if (!wxEl) return;
    setPlace(place.label);
    fetch('https://api.open-meteo.com/v1/forecast?latitude=' + place.lat + '&longitude=' + place.lon +
      '&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m' +
      '&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max' +
      '&temperature_unit=fahrenheit&timezone=auto&forecast_days=3')
      .then(function (r) { return r.json(); })
      .then(function (w) {
        var c = w.current, d = w.daily;
        if (!c || !d) throw new Error('weather');
        if (wxEl.getAttribute('data-compact') === 'true') {
          wxEl.innerHTML = '<strong>' + Math.round(c.temperature_2m) + '°F</strong> ' + (CODES[c.weather_code] || '') +
            ' · Today ' + Math.round(d.temperature_2m_max[0]) + '°/' + Math.round(d.temperature_2m_min[0]) + '°' +
            ' · Rain ' + (d.precipitation_probability_max[0] || 0) + '%';
          return;
        }
        var days = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
        var rows = d.time.map(function (t, i) {
          var dt = new Date(t + 'T12:00:00');
          return '<tr><td>' + days[dt.getDay()] + '</td><td>' +
            Math.round(d.temperature_2m_max[i]) + '°/' + Math.round(d.temperature_2m_min[i]) + '°</td>' +
            '<td>' + (d.precipitation_probability_max[i] || 0) + '%</td></tr>';
        }).join('');
        wxEl.innerHTML =
          '<p style="font-size:32px;margin:4px 0"><strong>' + Math.round(c.temperature_2m) + '°F</strong> ' +
          (CODES[c.weather_code] || '') + '</p>' +
          '<p class="live-stamp">Humidity ' + c.relative_humidity_2m + '% · Wind ' +
          Math.round(c.wind_speed_10m) + ' mph</p>' +
          '<table class="report-table"><thead><tr><th>Day</th><th>H/L</th><th>Rain</th></tr></thead>' +
          '<tbody>' + rows + '</tbody></table>';
      })
      .catch(function () { wxEl.innerHTML = '<p class="live-stamp">Weather unavailable.</p>'; });
  }

  function labelFor(lat, lon) {
    return fetch('https://api.bigdatacloud.net/data/reverse-geocode-client?latitude=' + lat + '&longitude=' + lon + '&localityLanguage=en')
      .then(function (r) { return r.json(); })
      .then(function (j) {
        var city = j.city || j.locality || '';
        var state = j.principalSubdivisionCode || j.principalSubdivision || '';
        return [city, state].filter(Boolean).join(', ') || 'Your location';
      })
      .catch(function () { return 'Your location'; });
  }

  function init() {
    if (!document.getElementById('weather-now')) return;
    if (!navigator.geolocation) { renderWeather(FALLBACK); return; }
    navigator.geolocation.getCurrentPosition(function (pos) {
      var lat = pos.coords.latitude, lon = pos.coords.longitude;
      labelFor(lat, lon).then(function (label) {
        renderWeather({ lat: lat, lon: lon, label: label });
      });
    }, function () {
      renderWeather(FALLBACK);
    }, { timeout: 4000, maximumAge: 600000 });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
