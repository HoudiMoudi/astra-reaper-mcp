"""project_export_audio: section, source, restored settings and file checks.

The Lua half runs the real handler under lupa against a stubbed `reaper`
that stores project info keys. The Python half fakes the bridge response.
"""

import asyncio
import os
import time
from pathlib import Path

import pytest
from mcp.server.fastmcp import FastMCP

from reaper_mcp.tools import project_tools
from reaper_mcp_shared.error_codes import ReaperMCPError

LUA_SRC = Path(__file__).resolve().parent.parent / "reaper_scripts" / "reaper_mcp_server.lua"

# A dialog left on "selected items via master", time selection, normalizing,
# with a tail and "add to project" on. &2048 (2nd pass) must survive.
USER_SETTINGS = {
    "RENDER_FILE": "/user/renders", "RENDER_PATTERN": "final", "RENDER_FORMAT": "user-format",
    "RENDER_SETTINGS": 2048 | 64 | 8, "RENDER_BOUNDSFLAG": 2, "RENDER_STARTPOS": 1.0,
    "RENDER_ENDPOS": 2.0, "RENDER_TAILFLAG": 3, "RENDER_NORMALIZE": 65, "RENDER_ADDTOPROJ": 3,
}


@pytest.fixture
def bridge():
    lupa = pytest.importorskip("lupa.lua54")
    source = LUA_SRC.read_text(encoding="utf-8")
    start = source.index("function project.project_export_audio(p)")
    end = source.index("\nend\n", start)
    runtime = lupa.LuaRuntime()
    runtime.execute(
        """
        project, info, during, fail = {}, {}, nil, false
        reaper = {
          CountSelectedTracks = function() return 0 end,
          GetSetProjectInfo = function(_, key, value, set)
            if set then info[key] = value end
            return info[key]
          end,
          GetSetProjectInfo_String = function(_, key, value, set)
            if key == "RENDER_TARGETS" then return true, "/out/a.wav;/out/b.wav" end
            if set then info[key] = value end
            return true, info[key]
          end,
          Main_OnCommand = function(id)
            assert(id == 42230, "unexpected action " .. id)
            during = {}
            for k, v in pairs(info) do during[k] = v end
            if fail then error("render exploded") end
          end,
        }
        """
    )
    runtime.execute(source[start:end] + "\nend\n")
    for key, value in USER_SETTINGS.items():
        runtime.globals().info[key] = value
    handler = runtime.eval("project.project_export_audio")

    def call(**params):
        base = {"render_dir": "/out", "render_pattern": "a.wav", "format_code": "evaw"}
        return handler(runtime.table_from({**base, **params}))

    call.lua = runtime.globals()
    return call


def test_section_is_rendered_with_custom_bounds_and_no_tail(bridge):
    result = bridge(start=10.0, end=20.0)
    during = bridge.lua.during
    assert during.RENDER_BOUNDSFLAG == 0
    assert (during.RENDER_STARTPOS, during.RENDER_ENDPOS) == (10.0, 20.0)
    assert during.RENDER_TAILFLAG == 0
    assert (result["start"], result["end"]) == (10.0, 20.0)


def test_without_a_section_the_dialogs_range_is_kept_and_reported(bridge):
    result = bridge()
    assert bridge.lua.during.RENDER_BOUNDSFLAG == 2
    assert bridge.lua.during.RENDER_TAILFLAG == 3
    assert result["bounds_flag"] == 2
    assert result["start"] is None


@pytest.mark.parametrize("source, bits", [("master", 0), ("stems", 3)])
def test_source_replaces_leftover_dialog_source(bridge, source, bits):
    bridge(source=source, render_pattern="x")
    assert bridge.lua.during.RENDER_SETTINGS == 2048 | bits
    assert bridge.lua.during.RENDER_ADDTOPROJ == 0


def test_only_raw_turns_off_postprocessing(bridge):
    bridge()
    assert bridge.lua.during.RENDER_NORMALIZE == 65
    bridge(raw=True)
    assert bridge.lua.during.RENDER_NORMALIZE == 0


@pytest.mark.parametrize("fail", [False, True])
def test_users_settings_are_restored(bridge, fail):
    bridge.lua.fail = fail
    result = bridge(start=10.0, end=20.0, raw=True)
    assert bridge.lua.during.RENDER_PATTERN == "a.wav"
    assert dict(bridge.lua.info.items()) == USER_SETTINGS
    if fail:
        assert result[0] is None
        assert "render exploded" in result[1]


def test_targets_are_split(bridge):
    assert list(bridge()["targets"].values()) == ["/out/a.wav", "/out/b.wav"]


def test_half_a_section_is_refused(bridge):
    assert bridge(start=1.0)[0] is None
    assert bridge.lua.during is None


@pytest.fixture
def export(monkeypatch):
    """Call the tool with a fake bridge. `write` runs in place of the render."""
    calls = []

    def run(path, write=lambda: None, reply=None, **params):
        class FakeClient:
            async def execute(self, command, **kwargs):
                return {}

            async def execute_long(self, command, **kwargs):
                calls.append(kwargs)
                write()
                data = {"bounds_flag": 0, "postprocessing_flags": 0, "targets": [str(path)]}
                return {"success": True, "data": {**data, **(reply or {})}}

        monkeypatch.setattr("reaper_mcp.main.client", FakeClient())
        mcp = FastMCP("test")
        project_tools.register(mcp)
        fn = mcp._tool_manager.get_tool("project_export_audio").fn
        return asyncio.run(fn(path=str(path), **params))

    run.calls = calls
    return run


def test_reports_the_written_file(export, tmp_path):
    out = tmp_path / "mix.wav"
    result = export(out, lambda: out.write_bytes(b"audio"), start=1, end=2, raw=True)
    assert result["rendered"] is True
    assert result["files"] == [{"path": str(out), "size_bytes": 5}]
    assert result["bounds"] == "custom"
    assert result["postprocessing"] is False
    assert export.calls[0]["start"] == 1
    assert export.calls[0]["raw"] is True


def test_falls_back_to_the_path_when_reaper_lists_no_targets(export, tmp_path):
    out = tmp_path / "mix.wav"
    # An empty Lua table arrives as a JSON object.
    result = export(out, lambda: out.write_bytes(b"audio"), reply={"targets": {}})
    assert result["files"][0]["path"] == os.path.realpath(out)


def test_stems_without_a_file_list_are_not_called_rendered(export, tmp_path):
    result = export(tmp_path / "x.wav", reply={"targets": []}, source="stems", track_indices="[0]")
    assert result["rendered"] is False


def test_missing_file_is_an_error(export, tmp_path):
    with pytest.raises(ReaperMCPError, match="did not write"):
        export(tmp_path / "mix.wav")


def test_empty_file_is_an_error(export, tmp_path):
    out = tmp_path / "mix.wav"
    with pytest.raises(ReaperMCPError, match="empty file"):
        export(out, out.touch)


def test_older_file_is_not_taken_for_the_new_render(export, tmp_path):
    out = tmp_path / "mix.wav"
    out.write_bytes(b"old")
    os.utime(out, (time.time() - 60,) * 2)
    with pytest.raises(ReaperMCPError, match="older file"):
        export(out)


@pytest.mark.parametrize("section", [
    {"start": 1}, {"end": 1}, {"start": 2, "end": 2}, {"start": -1, "end": 2},
    {"start": 0, "end": float("inf")}, {"start": float("nan"), "end": 2},
])
def test_bad_sections_never_reach_reaper(export, tmp_path, section):
    with pytest.raises(ReaperMCPError):
        export(tmp_path / "mix.wav", **section)
    assert export.calls == []
