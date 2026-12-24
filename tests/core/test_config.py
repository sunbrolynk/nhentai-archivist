# Standard library
import logging
import os
from pathlib import Path

# Third party
import pytest

# Internal
from app.core.config import IGNORED_KEYS, ConfigError, SecretStr, load_settings
from tests.conftest import API_KEY


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    return tmp_path / "config.toml"


def write(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def test_defaults_match_the_rust_config_when_nothing_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    settings = load_settings({}, tmp_path / "absent.toml")
    assert settings.circumvent_load_balancer is False
    assert settings.cleanup_temporary_files is True
    assert settings.debug is False
    assert settings.download_workers == 5
    assert settings.filename_title_type == "English"
    assert settings.library_split == 0
    assert settings.nhentai_tags is None
    assert settings.sleep_interval == 50000
    assert settings.nhentai_api_key is None
    assert settings.library_path == tmp_path / "hentai"
    assert settings.database_path == tmp_path / "db" / "db.sqlite"
    assert settings.downloadme_filepath == tmp_path / "config" / "downloadme.txt"
    assert settings.dontdownloadme_filepath == tmp_path / "config" / "dontdownloadme.txt"


def test_env_wins_over_the_file_and_the_file_wins_over_defaults(config_file: Path) -> None:
    write(
        config_file, 'DOWNLOAD_WORKERS = 3\nLIBRARY_SPLIT = 100\nFILENAME_TITLE_TYPE = "Pretty"\n'
    )
    settings = load_settings({"DOWNLOAD_WORKERS": "7", "DEBUG": "true"}, config_file)
    assert settings.download_workers == 7  # env over file
    assert settings.library_split == 100  # file over default
    assert settings.filename_title_type == "Pretty"
    assert settings.debug is True  # env over default
    assert settings.sleep_interval == 50000  # untouched default


def test_env_values_keep_their_toml_types(config_file: Path) -> None:
    settings = load_settings(
        {"NHENTAI_TAGS": '["tag:ffm-threesome", "pages:<4"]', "LIBRARY_PATH": "/srv/lib 1"},
        config_file,
    )
    assert settings.nhentai_tags == ("tag:ffm-threesome", "pages:<4")
    assert settings.library_path == Path("/srv/lib 1")
    with pytest.raises(ConfigError, match="NHENTAI_TAGS"):
        load_settings({"NHENTAI_TAGS": "tag:ffm-threesome"}, config_file)


@pytest.mark.parametrize("key", IGNORED_KEYS)
@pytest.mark.parametrize("source", ["env", "file"])
def test_ignored_rust_keys_give_a_notice_naming_only_the_key(
    key: str, source: str, config_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "cookie-value-that-must-not-leak"
    env = {key: secret} if source == "env" else {}
    write(config_file, f'{key} = "{secret}"\n' if source == "file" else "")
    caplog.set_level(logging.INFO, logger="app.core.config")
    load_settings(env, config_file)
    notices = [r.getMessage() for r in caplog.records if "is ignored" in r.getMessage()]
    assert notices == [f"config key {key} is not used and is ignored"]
    assert secret not in caplog.text


def test_unknown_keys_are_ignored_without_a_notice(
    config_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(config_file, 'SOMETHING_ELSE = "x"\nDOWNLOAD_WORKERS = 2\n')
    caplog.set_level(logging.INFO, logger="app.core.config")
    assert load_settings({}, config_file).download_workers == 2
    assert "is ignored" not in caplog.text
    assert "SOMETHING_ELSE" not in caplog.text


@pytest.mark.parametrize(
    ("key", "toml_value"),
    [
        ("DEBUG", '"wrong-value-xyz"'),
        ("CLEANUP_TEMPORARY_FILES", "1"),
        ("DOWNLOAD_WORKERS", '"wrong-value-xyz"'),
        ("DOWNLOAD_WORKERS", "-1"),
        ("LIBRARY_SPLIT", "true"),
        ("SLEEP_INTERVAL", "1.5"),
        ("FILENAME_TITLE_TYPE", '"wrong-value-xyz"'),
        ("NHENTAI_TAGS", '"wrong-value-xyz"'),
        ("NHENTAI_TAGS", "[1, 2]"),
        ("LIBRARY_PATH", "12345"),
        ("DATABASE_PATH", '""'),
        ("NHENTAI_API_KEY", "12345"),
    ],
)
def test_wrong_type_names_the_key_and_not_the_value(
    key: str, toml_value: str, config_file: Path
) -> None:
    write(config_file, f"{key} = {toml_value}\n")
    with pytest.raises(ConfigError) as caught:
        load_settings({}, config_file)
    assert key in str(caught.value)
    assert "wrong-value-xyz" not in str(caught.value)
    assert "12345" not in str(caught.value)


def test_search_terms_that_are_not_utf8_name_the_key_not_the_term(config_file: Path) -> None:
    bad = "tag:caf\udce9"
    with pytest.raises(ConfigError) as caught:
        load_settings({"NHENTAI_TAGS": f'["tag:ok", "{bad}"]'}, config_file)
    assert "NHENTAI_TAGS" in str(caught.value)
    assert bad not in str(caught.value) and "caf" not in str(caught.value)
    settings = load_settings({"NHENTAI_TAGS": '["tag:ok", "tag:café"]'}, config_file)
    assert settings.nhentai_tags == ("tag:ok", "tag:café")


def test_nul_in_a_path_is_rejected_from_env_and_file(config_file: Path) -> None:
    with pytest.raises(ConfigError, match="LIBRARY_PATH"):
        load_settings({"LIBRARY_PATH": "/srv/lib\0/x"}, config_file)
    write(config_file, 'DATABASE_PATH = "/srv/db\\u0000.sqlite"\n')
    with pytest.raises(ConfigError, match="DATABASE_PATH"):
        load_settings({}, config_file)
    write(config_file, 'DATABASE_PATH = "~/db.sqlite"\n')
    assert load_settings({}, config_file).database_path == Path.home() / "db.sqlite"


def test_api_key_is_stripped_and_blank_means_anonymous(config_file: Path) -> None:
    settings = load_settings({"NHENTAI_API_KEY": f"  {API_KEY}\n"}, config_file)
    assert settings.nhentai_api_key == SecretStr(API_KEY)
    assert load_settings({"NHENTAI_API_KEY": "   "}, config_file).nhentai_api_key is None
    write(config_file, f'NHENTAI_API_KEY = "{API_KEY}"\n')
    assert load_settings({"NHENTAI_API_KEY": ""}, config_file).nhentai_api_key is None


@pytest.mark.parametrize("bad", ["key with space", "key\r\nX-Injected: 1", "kéy", "key\x7f"])
def test_api_key_that_cannot_go_in_a_header_is_rejected_without_echoing_it(
    bad: str, config_file: Path
) -> None:
    with pytest.raises(ConfigError) as caught:
        load_settings({"NHENTAI_API_KEY": bad}, config_file)
    assert "NHENTAI_API_KEY" in str(caught.value)
    assert bad.strip() not in str(caught.value)


def test_api_key_never_shows_in_repr_str_or_logs(
    config_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(config_file, f'NHENTAI_API_KEY = "{API_KEY}"\n', mode=0o644)
    caplog.set_level(logging.DEBUG)
    settings = load_settings({}, config_file)
    assert settings.nhentai_api_key is not None
    assert settings.nhentai_api_key.get_secret_value() == API_KEY
    for shown in (repr(settings), str(settings), caplog.text, repr(settings.nhentai_api_key)):
        assert API_KEY not in shown
    assert "nhentai_api_key=***" in repr(settings)


def test_secret_str_equality_compares_values_not_identity() -> None:
    assert SecretStr("a") == SecretStr("a")
    assert SecretStr("a") != SecretStr("b")
    assert SecretStr("a") != "a"


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX only")
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660])
def test_readable_config_holding_a_key_warns_only_when_others_can_read_it(
    config_file: Path, caplog: pytest.LogCaptureFixture, mode: int
) -> None:
    caplog.set_level(logging.WARNING, logger="app.core.config")
    write(config_file, f'NHENTAI_API_KEY = "{API_KEY}"\n', mode=mode)
    load_settings({}, config_file)
    assert "chmod 600" in caplog.text
    assert API_KEY not in caplog.text
    caplog.clear()
    write(config_file, f'NHENTAI_API_KEY = "{API_KEY}"\n', mode=0o600)
    load_settings({}, config_file)
    write(config_file, "DEBUG = true\n", mode=0o644)
    load_settings({}, config_file)
    assert "chmod 600" not in caplog.text


def test_invalid_toml_fails_naming_the_file_without_its_contents(config_file: Path) -> None:
    write(config_file, f'NHENTAI_API_KEY = "{API_KEY}"\nDEBUG = \n')
    with pytest.raises(ConfigError) as caught:
        load_settings({}, config_file)
    assert str(config_file) in str(caught.value)
    assert "not valid TOML" in str(caught.value)
    assert API_KEY not in str(caught.value)


NOT_ROOT = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="root reads files whatever their mode"
)


def assert_hides_its_source(error: BaseException) -> None:
    assert error.__cause__ is None
    assert error.__suppress_context__ is True


def test_a_non_utf8_config_file_fails_without_quoting_its_bytes(config_file: Path) -> None:
    config_file.write_bytes(b'LIBRARY_PATH = "./h\xe9ntai/"\n')
    with pytest.raises(ConfigError) as caught:
        load_settings({}, config_file)
    message = str(caught.value)
    assert message == f"{config_file} is not UTF-8 text; save it as UTF-8"
    assert "\xe9" not in message and "ntai" not in message
    assert_hides_its_source(caught.value)
    config_file.write_bytes('LIBRARY_PATH = "./h\xe9ntai/"\n'.encode())
    assert load_settings({}, config_file).library_path.name == "h\xe9ntai"


def test_a_directory_at_the_config_path_is_an_error_not_defaults(config_file: Path) -> None:
    config_file.mkdir()
    with pytest.raises(ConfigError, match="could not be read") as caught:
        load_settings({}, config_file)
    assert str(caught.value).startswith(str(config_file))
    assert_hides_its_source(caught.value)


def test_a_missing_config_file_gives_the_defaults(config_file: Path) -> None:
    settings = load_settings({}, config_file)
    assert settings.download_workers == 5 and settings.sleep_interval == 50000
    write(config_file, "DOWNLOAD_WORKERS = 2\n")
    assert load_settings({}, config_file).download_workers == 2


@NOT_ROOT
def test_an_unreadable_config_file_fails_with_permission_denied(config_file: Path) -> None:
    write(config_file, "DEBUG = true\n", mode=0)
    try:
        with pytest.raises(ConfigError) as caught:
            load_settings({}, config_file)
    finally:
        config_file.chmod(0o600)
    assert str(caught.value) == f"{config_file} could not be read: Permission denied"
    assert_hides_its_source(caught.value)
    assert load_settings({}, config_file).debug is True


@NOT_ROOT
def test_a_config_file_in_an_unreadable_folder_fails_with_permission_denied(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    config_file = write(folder / "config.toml", "DEBUG = true\n")
    folder.chmod(0)
    try:
        with pytest.raises(ConfigError) as caught:
            load_settings({}, config_file)
    finally:
        folder.chmod(0o700)
    assert str(caught.value) == f"{config_file} could not be read: Permission denied"
    assert load_settings({}, config_file).debug is True


def test_a_path_in_a_symlink_loop_names_the_key_not_the_path(
    tmp_path: Path, config_file: Path
) -> None:
    (tmp_path / "loop-a").symlink_to(tmp_path / "loop-b")
    (tmp_path / "loop-b").symlink_to(tmp_path / "loop-a")
    looped = str(tmp_path / "loop-a" / "library")
    with pytest.raises(ConfigError) as caught:
        load_settings({"LIBRARY_PATH": looped}, config_file)
    assert str(caught.value) == "LIBRARY_PATH could not be resolved: RuntimeError"
    assert "loop-a" not in str(caught.value)
    assert_hides_its_source(caught.value)
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    resolved = load_settings({"LIBRARY_PATH": str(tmp_path / "link")}, config_file)
    assert resolved.library_path == tmp_path / "real"


def test_an_unknown_home_user_names_the_key_not_the_user(config_file: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        load_settings({"DATABASE_PATH": "~nosuchuser-zq81/db.sqlite"}, config_file)
    assert str(caught.value) == "DATABASE_PATH could not be resolved: RuntimeError"
    assert "nosuchuser" not in str(caught.value)
    assert_hides_its_source(caught.value)


@pytest.mark.parametrize("toml_value", ["0", "17", "-1", "true", "false", "4.0", '"5"'])
def test_download_workers_outside_1_to_16_is_rejected_with_the_range(
    toml_value: str, config_file: Path
) -> None:
    write(config_file, f"DOWNLOAD_WORKERS = {toml_value}\n")
    with pytest.raises(ConfigError, match="^DOWNLOAD_WORKERS must be a whole number from 1 to 16$"):
        load_settings({}, config_file)


@pytest.mark.parametrize("value", ["1", "16"])
def test_download_workers_from_1_to_16_is_accepted_from_env_and_file(
    value: str, config_file: Path
) -> None:
    assert load_settings({"DOWNLOAD_WORKERS": value}, config_file).download_workers == int(value)
    write(config_file, f"DOWNLOAD_WORKERS = {value}\n")
    assert load_settings({}, config_file).download_workers == int(value)
    with pytest.raises(ConfigError, match="from 1 to 16"):
        load_settings({"DOWNLOAD_WORKERS": "0"}, config_file)


@pytest.mark.parametrize("toml_value", ["-1", "true", "1.5", '"3"'])
def test_counts_below_0_or_not_whole_numbers_are_rejected_with_the_exact_message(
    toml_value: str, config_file: Path
) -> None:
    write(config_file, f"LIBRARY_SPLIT = {toml_value}\n")
    with pytest.raises(ConfigError, match="^LIBRARY_SPLIT must be a whole number of 0 or more$"):
        load_settings({}, config_file)


@pytest.mark.parametrize("value", [0, 9223372036854775807])
def test_counts_from_0_up_to_the_largest_toml_integer_are_accepted(
    value: int, config_file: Path
) -> None:
    write(config_file, f"LIBRARY_SPLIT = {value}\n")
    assert load_settings({}, config_file).library_split == value
