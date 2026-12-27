-- Manual one-second capture. Run only in an isolated, disposable project
-- with exactly one Astra Listen Spike instance and continuous playback.
local r = reaper
local NS = "AstraListenSpike_v1"
local function attach() r.gmem_attach(NS) end
local function get(i) return r.gmem_read(i) end
local function set(i, v) r.gmem_write(i, v) end
local function report(msg) r.ShowMessageBox(msg, "Astra Listen Spike", 0) end
if r.GetPlayState() ~= 1 then report("Start playback (not recording) first."); return end
if r.ShowMessageBox("Capture one second of this disposable test project locally?\nUse just one tap in one project tab. No audio is uploaded.",
    "Astra Listen Spike", 1) ~= 1 then return end
if r.GetPlayState() ~= 1 then report("Playback stopped."); return end
attach()
if get(0) ~= 0 then report("Another request is active. Do not run twice."); return end
local token = math.floor(r.time_precise() * 1000000) + 1
if token == get(2) then token = token + 1 end
local base = r.GetResourcePath() .. "/AstraListenSpike_" .. os.date("%Y%m%d_%H%M%S") .. "_" .. string.format("%.0f", token)
local path, temp = base .. ".wav", base .. ".wav.part"
local function exists(p) local f = io.open(p, "rb"); if f then f:close(); return true end; return false end
if exists(path) or exists(temp) then report("Output already exists."); return end
local started = r.time_precise()
local file, finished = nil, false
local rate, frames, pos, clipped = 0, 0, 0, 0
local function release()
    attach()
    if get(0) == token then set(0, 0) end
    if file then file:close(); file = nil end
    if not finished then os.remove(temp) end
end
r.atexit(release)
set(2, 0)
set(0, token)
local function fail(msg)
    release()
    report(msg)
end
local function write(data)
    local ok, err = file:write(data)
    if not ok then error(err or "write failed") end
end
local function pcm(v)
    if v ~= v or v == math.huge or v == -math.huge then error("Invalid sample") end
    if v > 1 or v < -1 then clipped = clipped + 1 end
    return math.max(-32768, math.min(32767, math.floor(v * 32768 + 0.5)))
end
local tick
local function step()
    attach()
    if get(0) ~= token then return fail("Capture request was replaced.") end
    if not file then
        if get(2) ~= token then
            if r.GetPlayState() ~= 1 then return fail("Playback interrupted before completion.") end
            if r.time_precise() - started > 5 then return fail("No completed capture. Check the FX and playback.") end
            r.defer(tick)
            return
        end
        if get(5) ~= 0 then return fail("Tap rejected or interrupted the capture.") end
        rate, frames = math.tointeger(get(3)), math.tointeger(get(4))
        if not rate or not frames or rate < 8000 or rate > 192000 or frames ~= rate then
            return fail("Invalid capture metadata.")
        end
        local err
        file, err = io.open(temp, "wb")
        if not file then return fail("Cannot open output: " .. tostring(err)) end
        write(string.pack("<c4I4c4c4I4I2I2I4I4I2I2c4I4",
            "RIFF", 36 + frames * 4, "WAVE", "fmt ", 16, 1, 2, rate, rate * 4, 4, 16, "data", frames * 4))
    end
    if get(2) ~= token or get(5) ~= 0 then return fail("Capture changed during export.") end
    local chunk = {}
    local limit = math.min(frames, pos + 2048)
    while pos < limit do
        chunk[#chunk + 1] = string.pack("<i2i2", pcm(get(16 + pos * 2)), pcm(get(17 + pos * 2)))
        pos = pos + 1
    end
    write(table.concat(chunk))
    if pos < frames then r.defer(tick); return end
    local ok, err = file:close(); file = nil
    if not ok then return fail("Close failed: " .. tostring(err)) end
    if exists(path) then return fail("Output appeared during export; not replacing it.") end
    ok, err = os.rename(temp, path)
    if not ok then return fail("Rename failed: " .. tostring(err)) end
    finished = true
    release()
    report("Saved locally:\n" .. path .. "\nClipped source samples: " .. clipped)
end
-- Forward declaration via local closure, not a shared global.
tick = function()
    local ok, err = pcall(step)
    if not ok then fail(tostring(err)) end
end
tick()
