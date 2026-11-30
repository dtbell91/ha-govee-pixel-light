# Govee Pixel Light (H8630) for Home Assistant

Unofficial; not affiliated with or endorsed by Govee.

Shows any picture or animated GIF on a Govee H8630 Gaming Pixel Light (32×32) from Home Assistant
automations, with no need to create it in the Govee app first. It can also draw live weather,
scrolling text and built-in animated scenes, and run a **playlist** that the light rotates by itself,
with interruptions (e.g. a doorbell snapshot) that hand back to the playlist afterwards.

## How it works

1. The image is decoded (PNG/JPEG/GIF/WebP/APNG…), fitted to 32×32, and encoded as the light's
   "graffiti" effect: one PNG per frame, up to 100 frames, each with its own duration.
2. Home Assistant serves that file at `/api/govee_pixel/f/<md5>.bin` with the `ETag: "<md5>"`
   header the light's firmware checks. One-off images stay available for 10 minutes; playlist files
   are kept on disk for as long as a playlist uses them.
3. A `ptUrl` command goes to the light through Govee's AWS IoT MQTT broker, using your account's
   IoT certificate. The light downloads the file from Home Assistant over your LAN and shows it.
   The image never goes to Govee; only the short "fetch this URL" command uses the cloud. (The
   light's LAN API has no `ptUrl` handler, so that command cannot be sent locally.)
4. The light replies with the download result, so the action fails with an error when the light
   could not fetch the file.

With [local MQTT](#local-mqtt-no-cloud) the command in step 3 goes through Home Assistant's own
MQTT broker instead, and nothing uses Govee's cloud.

## Install

**HACS:** add this repository as a custom repository (type: Integration), install, and restart.

**Manual:** copy `custom_components/govee_pixel/` to `/config/custom_components/govee_pixel/` and
restart Home Assistant.

Then go to Settings → Devices & services → Add integration → **Govee Pixel Light**, choose
**Govee account**, and log in with your Govee Home account. The first login from a new client asks
for the code Govee emails you.

This integration runs alongside other Govee integrations. It uses its own login session.

### Local MQTT (no cloud)

For a light running local-MQTT custom firmware: the light's MQTT client is pointed at a broker on
the light itself, which bridges to Home Assistant's MQTT broker. Choose **Local MQTT** when adding
the integration and enter the topic prefix the light's bridge uses (default `govee/h8630/`). Home
Assistant's MQTT integration must be set up. No Govee account is needed.

The light is expected on these topics (under the prefix):

| Topic | |
|---|---|
| `cmd` | Commands to the light (the same JSON it receives from Govee's broker) |
| `state` | The light's replies and status reports |
| `lwt` | The light's MQTT last will |
| `bridge/state` | `1` / `0`, retained: whether the light's bridge to this broker is connected |
| `telemetry` | Optional, retained: device health, e.g. `{"rssi": -65, "uptime": 3600, "mem_available_kb": 71000, "udisk_free_kb": 236000, "ip": "192.168.1.20", "firmware": "3.2.0", "base": "1.00.91", "profile": "local", "slot": "B"}` |
| `button` | Optional: `{"button": "power" \| "mode" \| "volume" \| "customize", "action": "press" \| "long_press"}` |
| `jack` | Optional, retained: `{"headphones": false, "microphone": false}` |

Setup asks the light for its status and uses its reply to identify it. A light set up through a
Govee account entry has to be removed from that entry first. Playlists belong to the entry, so
recreate them on the local entry.

### pixeld (custom firmware, native mode)

On the custom firmware's native mode, Govee's software is replaced by **pixeld**, which draws the panel
itself. Choose **pixeld** when adding the integration (same topic prefix, default `govee/h8630/`), or switch an
existing local entry with **Reconfigure** (the device, entities and history are kept).

Compared with Govee's protocol:
- Images and animations travel over MQTT as PNG bytes (animations as full-colour APNG; GIF for pixeld builds
  older than APNG support), addressed by SHA-256. The light caches them and
  asks (`px/need`) only for what it doesn't have, so the light never needs to reach Home Assistant over HTTP.
- The light rotates the playlist itself and **keeps its place when the playlist changes**: editing items or
  refreshing a weather item doesn't restart the rotation or show a loading animation.
- An interruption (notification, `show_*` action) is shown over the playlist and ended with a resume.
- "Effect base URL", playback mode, resume method, re-apply and image encoding options don't apply.
- **Live streaming:** pixeld also accepts DDP on UDP port 4048 (32×32 RGB, row-major from the top-left, 1024
  pixels), as sent by LedFx, xLights, Hyperion and other WLED-style tools. Streamed frames take over the panel
  while they arrive; the playlist returns 2 s after they stop. Display shows `stream` meanwhile.
- **Updates:** the **pixeld** update entity offers new releases of [pixeld](https://github.com/dtbell91/pixeld).
  Installing one downloads it to Home Assistant, checks its SHA-256 and has the light fetch it from Home
  Assistant (the light never goes online; it must be able to reach Home Assistant's URL, as for voice). The light runs the new build on trial and keeps it once it has been healthy for a
  minute; if it fails to start or doesn't confirm, the light goes back to the build it had and the update
  reports the rollback. Older releases can be installed too (`update.install` with `version`). Needs a firmware
  whose native layer supports app updates (the entity's `light_supports_updates` attribute).

| Topic (under the prefix) | |
|---|---|
| `px/status` | `online` / `offline` (retained, last will) |
| `px/info` | Light identity: MAC, SKU, panel size, firmware versions, content formats and the card types it draws (retained) |
| `px/state` | `on`, `brightness`, `showing` (`off` / `playlist` / `image` / `idle`), current item, `held`, `item_ends` (Unix ms) (retained) |
| `px/set` | `{"on", "brightness", "resume", "next", "prev", "goto", "hold"}` (`goto`: an item's name; `hold`: stay on the item showing) |
| `px/show` | `{"key", "hold", "name"}` |
| `px/playlist` | `{"items": [{"name", "key", "duration"}]}` (retained) |
| `px/need` / `px/content/<key>` | The light asks for missing content; Home Assistant sends the bytes |
| `px/update/install` | `{"url", "sha256"}`: download and install a pixeld build (not retained); `px/update/rollback` returns to the previous build |
| `px/update/state` | `{"state", "version", "detail"}`: `installing`, `restarting`, `trial`, `ok`, `rolled_back`, `failed` (retained) |
| `telemetry`, `button`, `jack` | As above |

### Options

| Option | |
|---|---|
| Effect base URL | The address the *light* uses to reach Home Assistant. By default `http://<HA LAN IP>:<port>`. Set it by hand (e.g. `http://192.168.1.10:8123`) if HA uses SSL with a certificate the light would not trust, or if the detected IP is wrong. Plain HTTP on the LAN works. Keep it short: the light stores playlist URLs in ~128-character slots |
| Playlist playback | **On the light** (default): one command sends the whole playlist and the light rotates by itself. **From Home Assistant**: HA sends each item in turn (one MQTT command per item). If the light rejects a playlist, HA falls back to rotating it automatically |
| Resume after an interruption | **Re-send playlist** (default, confirmed by the light; cached items are not downloaded again) or **Switch back only** (experimental: just re-selects the light's stored playlist) |
| Re-apply the playlist if the light shows something else | On by default. At each refresh HA asks the light what it is showing; if it is on but not showing the playlist (after a power cut the light does not restore its playlist mode, or a scene was picked in the Govee app), the playlist is sent again. Turn off if you want scenes chosen elsewhere to stay |
| Refresh live items every | How often weather / URL / camera items are redrawn (default 15 min). Only items whose picture changed are downloaded again |
| Image encoding | **PNG frames** (default, verified) or **Automatic** (experimental): also uses the light's native GIF format when that is lossless and smaller, and sends 32×32 GIFs unchanged |

## Entities

| Entity | |
|---|---|
| Light | On/off and brightness. Effects: **Playlist** (start or resume the playlist) or one of the built-in animations (pauses the playlist until you pick Playlist again). Updated instantly: the light reports every change itself, including ones made with its buttons or other apps |
| Message (notify) | `notify.send_message` shows the text (with the title in front, if given), then the playlist resumes after 60 s |
| Display | What the light shows: `off`, `playlist`, `image` (something from Home Assistant), `govee_scene`, or (pixeld) `idle` / `stream` (live DDP frames) |
| Playlist / Playlist status | Playlist switch and status (see [Playlist](#playlist)) |
| Playlist item / Hold playlist | (pixeld) The item on screen; pick one to show it now. Hold keeps the light on the item showing (next / previous / picking an item still move it) |
| Last image | Preview of the last picture or animation sent |
| Power / Mode / Volume / Customize button | Event entities (`press`, `long_press`) for the light's physical buttons, for automations. The light still acts on each press itself. Local MQTT with `button` messages only |
| Headphones | Whether headphones are plugged in. Local MQTT with `jack` messages only |
| pixeld (update) | Installed and latest [pixeld](https://github.com/dtbell91/pixeld) release; install, release notes, specific versions. pixeld only |
| WiFi signal, Last boot, Memory available, Custom firmware (diagnostic) | From `telemetry` messages (Storage free and IP address are there too, disabled by default). The firmware version also shows on the device page. Local MQTT only |

The light, message and display entities become unavailable when the light can't be reached
(local MQTT: Home Assistant's broker connection, the light's `bridge/state` and its last will;
Govee account: the cloud connection).

## Action: `govee_pixel.show_image`

| Field | |
|---|---|
| `device_id` | The light (device selector), or a list of lights |
| `image_path` | Local file, e.g. `/config/www/govee/rain.gif` (`/config/www` and `/media` are allowed by default) |
| `image_url` | Picture or GIF to download |
| `image_entity` | An `image.*` or `camera.*` entity's current picture |
| `fit` | `contain` (letterbox, default), `cover` (crop), `stretch` |
| `resample` | `lanczos` (default, best for photos), `nearest` (keeps pixel art crisp), `box`, `bilinear` |
| `background` | RGB behind transparency and letterbox bars, default `[0, 0, 0]` |
| `frame_duration` | Override per-frame time in ms (30–30000); default is the GIF's own timing, or 100 ms |
| `max_frames` | Longer animations are thinned to this many frames (≤100) |

Give exactly one of `image_path`, `image_url` or `image_entity`. The action returns
`{devices: {<name>: {confirmed, frames, bytes}}}` and fails if the light reports that the
download failed. Each light also gets an `image.<name>_last_image` entity that shows an
upscaled preview of what was last sent.

Notes: animations up to ~15 KB match Govee's own scenes, and a 24-frame 32×32 GIF is ~12 KB.
Pixel art drawn at 32×32 looks best. Frames identical to the previous one are merged.

## Action: `govee_pixel.show_weather`

An animated weather icon with the temperature underneath, or a 3-day forecast, drawn live.

| Field | |
|---|---|
| `device_id` | The light(s) |
| `weather_entity` | A `weather.*` entity: its condition, temperature and unit are used |
| `forecast` | `true` shows the next three days (icon, high, low) from the entity's daily forecast |
| `condition` | Any Home Assistant weather condition (`sunny`, `clear-night`, `partlycloudy`, `cloudy`, `fog`, `rainy`, `pouring`, `lightning`, `lightning-rainy`, `snowy`, `snowy-rainy`, `hail`, `windy`, `exceptional`). Overrides the entity's |
| `temperature` | Number to show. Overrides the entity's |
| `temperature_unit` | `°C` / `°F`, picks the temperature colour (defaults to the entity's or the system unit) |

## Action: `govee_pixel.show_text`

A message in a chunky 3×5 pixel font (letters are shown in capitals). Text that fits is centred;
longer text scrolls, one pixel at a time. With pixeld an animation can have up to 600 frames, enough
for about 70 large characters; Govee's own firmware holds 100, so long messages scroll in bigger steps
there (at the same speed).

| Field | |
|---|---|
| `message` | The text |
| `color` | RGB; leave out for a rainbow |
| `background` | RGB, default black |
| `size` | `large` (about 4 characters at once) or `small` (about 8) |
| `frame_duration` | ms for the text to move one pixel, default 50 (about 20 pixels a second); lower is faster |
| `color_effect` | `none` (the `color`), `rainbow` (every letter a different colour, flowing along the message) or `cycle` (the whole message changing colour). Default: `rainbow` without a `color`, otherwise `none` |
| `motion` | `none` (default), `bounce` (the text hops up and down as it goes) or `wave` (the letters ripple) |
| `sparkles` | `true`: stars twinkle above and below the text |

The effects work on centred text too (it then loops every 2 s). The same options work for `text`
playlist items, e.g. `{message: "Well done!", color_effect: cycle, motion: bounce, sparkles: true}`.

## Action: `govee_pixel.show_animation`

One of the built-in animated scenes: `morning`, `bus`, `maths`, `reading`, `art`, `music`,
`sport`, `playground`, `lunch`, `homework`, `bedtime`, `heart`.

All four actions return `{devices: {<name>: {confirmed, frames, bytes}}}` and take an optional
`duration` (seconds): if the light's playlist is playing, what you show stays up that long (default
60) and then the playlist resumes. `duration: 0` keeps it on screen until
`govee_pixel.playlist_resume`. With no playlist playing, the image simply stays.

## Playlist

Each light has one playlist of up to 20 items, kept by Home Assistant and played by the light
itself. Items are any of the four content types above, with the same options as the matching
`show_*` action, and a duration in seconds (rounded to whole loops of an animation, at least one).

- `switch.<light>_playlist` starts / stops it (stopping clears the screen).
- `sensor.<light>_playlist_status`: `stopped`, `rotating` (on the light), `rotating_ha` (from Home
  Assistant), `interrupted`, `paused` or `error`; attributes list the items, when an interruption
  ends, the last error, and the light's last reported on/off state and mode. (The light does the rotating, so HA does not know which item is on screen.)
- `govee_pixel.playlist_add`: add an item, or replace the item with the same name (`name`,
  `item_type`, `options`, `duration`, optional `position`, optional `show_if`). With pixeld the duration is
  rounded to whole loops of an animation (at least one), so a scrolling message is never cut off part-way.
- `govee_pixel.playlist_update`: change an item in place, giving only what changes: `new_name`, `duration`,
  `options` (replaces them), `enabled` (off keeps the item but leaves it out of the rotation), `show_if` (empty
  removes it), `position`. `playlist_add` takes `enabled` too.
- `govee_pixel.playlist_remove` (`name`), `govee_pixel.playlist_clear`,
  `govee_pixel.playlist_resume`, `govee_pixel.playlist_refresh` (redraw everything now).
- pixeld: `govee_pixel.playlist_next`, `govee_pixel.playlist_previous`, `govee_pixel.playlist_show_item` (`name`:
  show it now for its full duration, then carry on) and `govee_pixel.playlist_hold` (`hold: true` stays on the item
  showing, `false` carries on). Each of the first three ends an interruption.

### Dashboard card

The integration comes with a dashboard card (loaded automatically; no resource to add):

```yaml
type: custom:govee-pixel-playlist-card
entity: sensor.<light>_playlist_status
```

It shows what's on the light with a bar counting down to the next item, previous / hold / next buttons, and
the playlist: switch items on and off, move them up and down, show one now, and tap one to edit it — its name,
time on screen, `show_if`, every option as JSON, and for live weather the pages under the sky (which, in what
order) and how long each shows, with how long they take to go round. Items can be added and removed there too.
Skipping, holding and showing an item need pixeld.

Changes are sent to the light straight away while the playlist is playing. Automatic re-sends
(refreshes, resuming after an interruption, re-applying) wait while the light is switched off, so
they never wake it; they catch up at the next refresh after it is back on. The light caches items
by URL and every file's URL is derived from its content, so only new or changed pictures are
downloaded. Playlist files are served by Home Assistant, so the light needs to be able to reach it
whenever it (re)loads the playlist.

### Dashboard items (pixeld)

With the pixeld connection type the playlist works as a small dashboard. Extra item types:

| `item_type` | Options | Shows |
|---|---|---|
| `clock` | `hour12` (false), `date` (`weekday_day` / `day_month` / `month_day` / `none`), `color`, `seconds` (bar along the bottom), `weather_background` (true), `weather_entity` | A clock drawn by the light itself in Home Assistant's time zone; keeps time without Home Assistant. With a live weather scene behind it: the sky and ground on top, the time below them and the date over the horizon. The weather comes from the playlist's `weather_live` item, or `weather_entity`; `weather_background: false` for a plain clock |
| `calendar` | `calendar_entity` (one or a list), `hours` ahead (24), `color`, `size` (`auto` / `large`) | The next day's events: a calendar page with the day, TDAY / TMRW / weekday and time, the names below (`+2` if more follow on later days). `auto`: small text wrapped onto up to 3 lines, a line too wide for the panel sliding in place, big scrolling text if it needs more; `large`: always big scrolling text (readable from further away). Left out when there are no events |
| `weather_live` | `weather_entity`, `temperature_unit`, `hour12` (sunrise/sunset times); optional `hourly_entity`, `fire_danger_entity`, `warnings_entity` (found automatically); how the pages under the sky are shown: `pages`, `page_seconds`, `temp_seconds`, `transition`, `restart_pages` (see below) | A live weather scene drawn by the light (see below) |
| `forecast_live` | `weather_entity`, `temperature_unit`, `page_seconds` (4: highs and lows, then days and rain chance) | The next three days, drawn by the light: animated icons, high and low, then the day and chance of rain, with a rain-chance bar under each day |
| `festive` | `scenes`, `scene_seconds` (15), `message`, `message_color`, `stockings` (4) (see below) | Christmas and New Year scenes drawn by the light, different every day of December |
| `now_playing` | `media_player_entity` (one or a list; optional with `this_room_only` or `areas`), `color`, `this_room_only`, `areas` | Album art with title and artist scrolling along the bottom, for the first listed player that's playing. Limited to a room, any other media player playing there is shown too (after the listed ones; those reporting a title and artwork first), so no list is needed. `this_room_only: true`: only while it plays in the light's area — the player itself is in that area, or what it reports playing on (`source`, e.g. a Spotify Connect device, incl. Music Assistant's "… \| Music Assistant") is the name of a media player or device there. `areas` (ids or names): count these areas as the room instead, e.g. an open-plan living, kitchen and dining split into three HA areas. Music on a phone is left out. With pixeld, a new track (or music starting) is shown straight away for the item's duration, then the rotation carries on (not over an image or message being shown) |

#### Festive scenes (`festive`)

Christmas and New Year, drawn live by the light like the weather: nothing is a fixed animation, so every day of
December looks a little different and every time the item comes round it shows something new.

| Scene | |
|---|---|
| `tree` | A tree with fairy lights in the day's colours, running through twinkle / chase / alternate / breathe / sparkle; baubles, a glowing star, snow falling, and one more present underneath every few days (the full pile on Christmas Day) |
| `advent` | An advent calendar (its doors in a different order each year): a door open for every day so far, today's swinging open, and the sleeps left until Christmas |
| `sleigh` | Santa and his reindeer over a snowy town (a different town each day; lit windows, smoking chimneys), the moon at its real phase, a new run every few seconds with Rudolph's nose lighting the way |
| `fireplace` | A fire lighting the room, stockings on the mantel (full on Christmas morning), a wreath with lights, candles |
| `elf` | The elf on the shelf, somewhere new every time the scene comes back (sitting on the shelf, peeking over the books, in the mug, hanging off the shelf), glancing about and blinking; a toy train runs across the floor now and then |
| `fireworks` | Rockets over a city by the water: peonies, rings, gold willows and glitter, reflected in the water |

The item shows one scene each time it comes round, and moves on to the next every `scene_seconds` while it is
on screen. Without `scenes`, the date picks them (the elf and the advent calendar until Christmas, Santa every
night up to it, fireworks on New Year's Eve and Day) and shuffles them each day. `message` scrolls along the
bottom of every scene but the advent calendar; without it, the scenes have their own on the big days ("MERRY
CHRISTMAS!", "SANTA IS ON HIS WAY!", "HAPPY NEW YEAR"). Use `show_if` to keep it to the season:

```yaml
action: govee_pixel.playlist_add
data:
  device_id: <your light>
  name: christmas
  item_type: festive
  duration: 30
  show_if: "{{ now().month == 12 or (now().month == 1 and now().day == 1) }}"
```

`weather_live` and `clock` also take `lights: true`: fairy lights strung across the top of the weather sky.

#### Live weather (`weather_live`, `forecast_live`)

These sit alongside the `weather` item (which stays as it is), so you can switch between the two. Home
Assistant sends the light just the weather data (current conditions and today's and the next hour's forecast,
if the weather entity has them) and the light draws the scene itself at 20 frames a second, so it changes all
the time without anything being re-sent:

- **Time and date:** the sun and moon cross the sky where they really are (from Home Assistant's location and
  the light's own clock), the moon at its real phase; dawn, daytime, sunset and night skies, stars and the odd
  shooting star on clear nights; leaves or blossom in a strong wind depending on the season.
- **Clouds** (`cloud_coverage`) drift with the **wind** (`wind_speed`, `wind_bearing`); wind streaks from
  22 km/h. **Rain, snow, sleet and hail** fall harder with the next hour's forecast precipitation and slant
  with the wind; thunderstorms flash with lightning. **UV index** grows the sun's halo and rays. Hot days
  shimmer, frosty or snowy ground glints, wet ground has puddles.
- **Under the sky**, in turn: the temperature with a bar showing where it is between today's low and high,
  then high/low, feels like (when 3° different), chance and amount of rain, wind speed and direction, UV
  index and level, and the next sunrise or sunset.

Data the weather entity doesn't have itself is looked for on its device: an hourly forecast on another weather
entity (the Bureau of Meteorology integration has a separate `… Hourly` entity) for the next hour's rain, the
UV index and cloud cover, today's **fire danger rating** (`… Fire Danger 0`), shown as a four-step gauge and the
rating in the Bureau's colours, and **warnings in force** (`… Warnings`), shown as a flashing page. Name them
with `hourly_entity`, `fire_danger_entity` and `warnings_entity` to use others.

How the pages under the sky are shown:

| Option | |
|---|---|
| `pages` | Which pages, in this order, from `temperature`, `warnings`, `high_low`, `feels_like`, `rain`, `wind`, `uv`, `fire`, `sun` (default: all, in that order). Each is still shown only when there is data for it; `[]` for the sky alone |
| `temp_seconds` | How long the temperature shows (default 6) |
| `page_seconds` | How long each other page shows (default 4) |
| `transition` | Seconds for one page to slide out and the next in (default 0.35; 0 cuts straight over) |
| `layout` | `bottom` (default): the sky on top, the pages under it; `top`: the pages on top, the sky and ground under them; `overlay`: the sky fills the panel and the pages are drawn over its lower part, outlined. A `clock` with the weather behind it takes `layout` too (the time under the scene, above it, or over it) |
| `lights` | Fairy lights strung across the top of the sky (also on a `clock`'s weather) |
| `restart_pages` | Each time the item comes round, start from the first page. By default it shows the first page, then carries on from where it left off, so a short item still gets through every page over a few turns |

```yaml
options:
  weather_entity: weather.home
  pages: [temperature, rain, wind, fire, sun]
  temp_seconds: 8
  page_seconds: 5
```

They need a pixeld build that draws them (its `px/info` lists `"cards"`); with an older build, or on Govee's
own firmware, they are shown as the `weather` / forecast animation instead. The item is redrawn when the
weather entity changes and at every refresh. Durations aren't rounded to animation loops.

```yaml
action: govee_pixel.playlist_add
data:
  device_id: <your light's device id>
  name: weather
  item_type: weather_live
  options: {weather_entity: weather.home}
  duration: 25
```

Any item can have `show_if`, a template: the item is in the rotation only while it renders true, e.g.
`{{ now().weekday() == 0 and now().hour >= 17 }}` for a Monday-evening bin reminder.

Items are redrawn a few seconds after the entities they use change (weather, calendars, media players and
anything a `show_if` template reads), as well as at every refresh. The light keeps its place in the
rotation when items come and go. `clock`, `show_if` and the immediate redraws need pixeld; on Govee's
protocol clock items are skipped.

## Generating GIF files

`scripts/generate_gifs.py` renders the same designs to GIF files (only Pillow needed), e.g. to
copy into `/config/www/` or to preview them:

```sh
pip install pillow
python3 scripts/generate_gifs.py all          # every design + preview_sheet.png in ./pixel_displays/
python3 scripts/generate_gifs.py weather rainy 17
python3 scripts/generate_gifs.py forecast sunny:24:13 partlycloudy:21:12 rainy:16:9
python3 scripts/generate_gifs.py text "Dinner time!" --color 255,200,0
python3 scripts/generate_gifs.py text "Well done!" --color-effect cycle --motion bounce --sparkles
python3 scripts/generate_gifs.py animation bedtime
```

## Examples

A playlist (run once, e.g. from Developer tools → Actions), then turn on `switch.<light>_playlist`:

```yaml
action: govee_pixel.playlist_add
data:
  device_id: <your light's device id>
  name: weather
  item_type: weather
  options: {weather_entity: weather.home}
  duration: 20
---
action: govee_pixel.playlist_add
data:
  device_id: <your light's device id>
  name: cat
  item_type: image
  options: {image_path: /config/www/govee/cat.gif, resample: nearest}
  duration: 15
```

Doorbell: show the camera for 30 seconds, then go back to the playlist:

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.doorbell
    to: "on"
actions:
  - action: govee_pixel.show_image
    data:
      device_id: <your light's device id>
      image_entity: camera.front_door
      fit: cover
      duration: 30
```

Live weather whenever it changes:

```yaml
triggers:
  - trigger: state
    entity_id: weather.home
actions:
  - action: govee_pixel.show_weather
    data:
      device_id: <your light's device id>
      weather_entity: weather.home
```

Tomorrow's forecast every evening:

```yaml
triggers:
  - trigger: time
    at: "19:00:00"
actions:
  - action: govee_pixel.show_weather
    data:
      device_id: <your light's device id>
      weather_entity: weather.home
      forecast: true
```

A routine reminder:

```yaml
triggers:
  - trigger: time
    at: "07:45:00"
actions:
  - action: govee_pixel.show_animation
    data:
      device_id: <your light's device id>
      animation: bus
  - delay: 30
  - action: govee_pixel.show_text
    data:
      device_id: <your light's device id>
      message: "Shoes on!"
      color: [255, 200, 0]
```

Your own GIFs, picked by a template (here: named after the weather state):

```yaml
actions:
  - action: govee_pixel.show_image
    data:
      device_id: <your light's device id>
      image_path: "/config/www/govee/{{ states('weather.home') }}.gif"
      resample: nearest
```

Doorbell camera snapshot when someone rings:

```yaml
actions:
  - action: govee_pixel.show_image
    data:
      device_id: <your light's device id>
      image_entity: camera.front_door
      fit: cover
```

## Disclaimer

- This is an unofficial project, not affiliated with, endorsed by or supported by Govee.
  "Govee" is used only to say which devices it works with.
- It talks to Govee's undocumented, private app API and MQTT broker. Its protocol details were
  worked out by analysing the public Govee Home Android app and the light's traffic, for
  interoperability. No Govee code, firmware, keys or other assets are included. Govee may
  change or block this at any time, and using unofficial clients may be against Govee's terms
  of service. Use it at your own risk.
- Much of the code was written with an AI assistant (Claude) and then tested by hand against
  a real H8630.
- Tested with the H8630 only. Other devices of the same type (goodsType 285/286) are detected
  but untested.
