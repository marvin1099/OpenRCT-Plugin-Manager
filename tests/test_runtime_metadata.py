from openrct_plugin_pm.models import Installation, InstalledFile
from openrct_plugin_pm.runtime_metadata import scan_runtime_metadata
from openrct_plugin_pm.serve import _installation_summary


def test_extracts_literal_and_top_level_constant_names_from_minified_js() -> None:
    source = (
        b'const N="Map size calculator";registerPlugin({name:N,main:()=>{}});'
        b'registerPlugin({name:"Other",main(){}});'
    )
    assert scan_runtime_metadata(source).names == ("Map size calculator", "Other")
    assert scan_runtime_metadata(source).resolved is True


def test_ignores_comments_and_string_text_that_look_like_registration() -> None:
    result = scan_runtime_metadata(
        b'// registerPlugin({name:"fake"})\nconst x="registerPlugin({name:\'fake\'})";'
    )
    assert result.names == ()
    assert result.resolved is True


def test_dynamic_or_ambiguous_names_are_unresolved() -> None:
    dynamic = scan_runtime_metadata(b"registerPlugin({name:getName(),main(){}});")
    ambiguous = scan_runtime_metadata(b'const NAME="A";const NAME="B";registerPlugin({name:NAME});')
    assert dynamic.names == ()
    assert not dynamic.resolved
    assert ambiguous.names == ()
    assert not ambiguous.resolved


def test_template_interpolation_is_not_resolved() -> None:
    result = scan_runtime_metadata(b"registerPlugin({name:`Plugin ${suffix}`});")
    assert result.names == ()
    assert not result.resolved


def test_ignores_registration_text_inside_regex_literals() -> None:
    result = scan_runtime_metadata(
        b'const pattern=/registerPlugin\\(\\{name:"Fake"\\}\\)/;'
        b'registerPlugin({name:"Real plugin"});'
    )
    assert result.names == ("Real plugin",)
    assert result.resolved


def test_source_size_limit_returns_unresolved_without_scanning() -> None:
    result = scan_runtime_metadata(b"x" * (2 * 1024 * 1024 + 1))
    assert result.names == ()
    assert not result.resolved


def test_v11_installation_summary_scans_only_manager_owned_js_files(tmp_path) -> None:
    (tmp_path / "plugin.js").write_text(
        'registerPlugin({name:"Runtime title",main(){}});', encoding="utf-8"
    )
    installation = Installation(
        "plugin-id",
        "Repository title",
        "Author",
        "https://example.test",
        1,
        None,
        (
            InstalledFile("plugin.js", "plugin.js", True, None),
            InstalledFile("readme.md", "readme.md", True, None),
        ),
    )
    enriched = _installation_summary(
        installation, plugin_dir=tmp_path, include_runtime_metadata=True
    )
    legacy = _installation_summary(installation, plugin_dir=tmp_path)
    assert enriched["runtime_names"] == ["Runtime title"]
    assert enriched["runtime_names_resolved"] is True
    assert "runtime_names" not in legacy
