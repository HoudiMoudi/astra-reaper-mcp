-- Run with Lua 5.3+ from repo root: lua prototypes/astra_listen/test_capture_mock.lua TEMP_DIR
-- TEMP_DIR must be an empty, writable directory. Does not run JSFX or REAPER.
local dir = assert(arg[1], "specify an empty scratch directory")
local script = "prototypes/astra_listen/capture_once.lua"
local function run(mode)
    local gmem, pending, messages = {}, {}, {}
    local clock, exit = 100, nil
    local published = false
    if mode == "busy" then gmem[0] = 999 end
    reaper = {
        GetPlayState = function() return 1 end,
        ShowMessageBox = function(msg, _, style)
            if style == 1 then return 1 end
            messages[#messages+1] = msg
            return 1
        end,
        gmem_attach = function(name) assert(name == "AstraListenSpike_v1") end,
        gmem_read = function(i) return gmem[i] or 0 end,
        gmem_write = function(i, v) gmem[i] = v end,
        GetResourcePath = function() return dir end,
        time_precise = function() return clock end,
        atexit = function(f) exit = f end,
        defer = function(f) pending[#pending+1] = f end
    }
    dofile(script)
    local steps = 0
    while #pending > 0 do
        steps = steps + 1
        assert(steps < 100, "defer never completed")
        clock = clock + 0.25
        if not published and mode ~= "timeout" then
            published = true
            gmem[3], gmem[4], gmem[5] = 8000, mode == "bad" and 9000 or 8000, 0
            for i = 0, 7999 do
                gmem[16 + i*2] = i == 0 and -1.2 or 0.25
                gmem[17 + i*2] = i == 0 and 1.2 or -0.25
            end
            gmem[2] = gmem[0]
        end
        table.remove(pending, 1)()
    end
    if exit then exit() end
    assert(#messages == 1, "expected exactly one status")
    if mode == "busy" then
        assert(gmem[0] == 999 and messages[1]:find("Another request"))
    else
        assert(gmem[0] == 0, "request not released")
    end
    return messages[1]
end

local msg = run("success")
local path = assert(msg:match("Saved locally:\n([^\n]+)"))
assert(msg:find("Clipped source samples: 2"))
local f = assert(io.open(path, "rb"))
local wav = f:read("*a")
f:close()
assert(#wav == 44 + 8000*4)
assert(wav:sub(1, 4) == "RIFF" and wav:sub(9, 12) == "WAVE")
assert(string.unpack("<I4", wav, 5) == #wav - 8)
assert(string.unpack("<I4", wav, 25) == 8000)
local a, b, c, d = string.unpack("<i2i2i2i2", wav, 45)
assert(a == -32768 and b == 32767 and c == 8192 and d == -8192)
assert(os.remove(path))
assert(run("bad"):find("Invalid capture metadata"))
assert(run("timeout"):find("No completed capture"))
assert(run("busy"):find("Another request"))
print("Lua mock: WAV export, clipping, malformed metadata, timeout, busy guard passed")
