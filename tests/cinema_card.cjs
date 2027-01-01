// Исполняем тот же шаблон, что и Button Card, сохраняя обработчики вместо разметки Lit.
const assert = require("node:assert/strict");
const card = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const render = new Function("states", "entity", "hass", "variables", "html",
  "'use strict';" + card.custom_fields.film.trim().slice(3, -3));
const player = card.entity;
const video = "a".repeat(32);
const art = "/api/image_proxy/image.gx1_poster?token=fixture";
const calls = [];
const click = {stopPropagation() {}};

function frame(status, app = "Jellyfin", ready = "on", id = video, url = art, extra = {}) {
  const handlers = [];
  const states = {
    [player]: {state: status, attributes: {media_content_id: video, media_title: "Фильм",
      media_duration: 7260, media_position: 75, ...extra}},
    "sensor.tv_app": {state: app},
    "binary_sensor.tv_ready": {state: ready},
    "image.gx1_poster": {state: "frame", attributes: {video: "jf-" + id, entity_picture: url}},
  };
  function html(strings, ...values) {
    return strings.map((str, i) => {
      const value = values[i];
      if (str.endsWith("@click=")) handlers.push(value);
      return str + (typeof value === "function" ? "" : (value ?? ""));
    }).join("");
  }
  const hass = {states, callService: (...args) => calls.push(args)};
  const text = render(states, states[player], hass, card.variables, html);
  assert.doesNotMatch(text, /NaN|undefined|Invalid Date/);
  return {text, handlers, states};
}

(async () => {
  const film = frame("playing");
  assert.match(film.text, /01:15.*02:01:00/s);
  assert.ok(film.text.includes(art));
  assert.equal(film.handlers.length, 6);
  for (const action of film.handlers) await action(click);
  assert.deepEqual(calls, [
    ["script", "tv_jellyfin_seek", {offset: -120}], ["script", "tv_jellyfin_seek", {offset: -30}],
    ["media_player", "media_play_pause", {entity_id: player}],
    ["script", "tv_jellyfin_seek", {offset: 30}], ["script", "tv_jellyfin_seek", {offset: 120}],
    ["script", "tv_jellyfin_stop", {}],
  ]);
  const tv = frame("paused", "Jellyfin", "on", video, art,
    {media_series_title: "Сериал", media_episode: 7, media_season: 2, media_title: "Начало"});
  assert.match(tv.text, /Сериал.*Сезон 2 · Серия 7 · Начало/s);
  assert.match(tv.text, /Продолжить/);
  assert.ok(tv.text.includes(art));
  for (const result of [frame("playing", "YouTube"), frame("paused", "Jellyfin", "off"),
    frame("idle"), frame("unavailable")]) {
    assert.equal(result.handlers.length, 0);
    assert.ok(!result.text.includes(art));
    assert.ok(!result.text.includes("Фильм"));
  }
  assert.equal(frame("buffering").handlers.length, 0);
  for (const result of [frame("playing", "Jellyfin", "on", "other"),
    frame("paused", "Jellyfin", "on", video, "https://invalid.example/image")]) {
    assert.equal(result.handlers.length, 6);
    assert.doesNotMatch(result.text, /<img/);
  }
  film.states["sensor.tv_app"].state = "YouTube";
  await film.handlers[2](click);
  tv.states[player] = {state: "paused", attributes: {media_content_id: "new"}};
  await tv.handlers[5](click);
  assert.equal(calls.length, 6);
  console.log("OK");
})().catch(e => { console.error(e); process.exitCode = 1; });
