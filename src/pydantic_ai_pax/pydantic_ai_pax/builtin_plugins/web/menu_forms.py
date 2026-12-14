"""Settings menus and forms as the page shows them: a plugin's form, a menu's rows, and an edit through a menu."""

from collections.abc import Awaitable, Callable, Sequence
from functools import partial

from anyio import to_thread
from pydantic.errors import PydanticInvalidForJsonSchema

from pydantic_ai_pax.builtin_plugins.web.protocol import Choice, MenuField, MenuInfo, PluginForm
from pydantic_ai_pax.plugins import PluginInfo
from pydantic_ai_pax.plugins.menus import Dialogs, FieldRow, SettingsMenu, while_open


def plugin_form(info: PluginInfo) -> PluginForm | None:
    """A settings form for a plugin that is on and takes settings, unless its model has no JSON Schema."""
    if info.settings_model is None or info.settings is None:
        return None
    try:
        schema = info.settings_model.model_json_schema(by_alias=True)
    except PydanticInvalidForJsonSchema:  # A type JSON Schema cannot express; its own menu or `/plugins add` still can.
        return None
    return PluginForm(json_schema=schema, values=info.settings.model_dump(mode='json', by_alias=True))


def _opens(menu: SettingsMenu, key: str) -> Callable[[], SettingsMenu]:
    build = menu.menus.get(key)
    if build is None:
        raise LookupError(f'{menu.source.title} has no menu {key!r}.')
    return build


def _submenu(menu: SettingsMenu, path: Sequence[str]) -> SettingsMenu:
    """The menu reached from `menu` by choosing each row of `path` in turn; builds them, so call it off the loop."""
    for key in path:
        menu = _opens(menu, key)()
    return menu


async def _edit_open(
    menu: SettingsMenu, path: Sequence[str], edit: Callable[[SettingsMenu], Awaitable[list[str]]]
) -> list[str]:
    """Edit the menu at `path` with it and each menu on the way open, as the terminal holds them while it shows one."""

    async def use() -> list[str]:
        if not path:
            return await edit(menu)
        # Building it may read files or the keyring, as its rows may.
        inner = await to_thread.run_sync(_opens(menu, path[0]))
        return await _edit_open(inner, path[1:], edit)

    return await while_open(menu, use)


def menu_info(menu: SettingsMenu, path: Sequence[str]) -> MenuInfo:
    """Every row of the menu at `path` with its current value; reads the menu's source, so call it off the loop."""
    menu = _submenu(menu, path)
    source = menu.source
    return MenuInfo(
        title=source.title,
        fields=[
            MenuField(
                key=row.key,
                label=row.label or row.key,
                description=row.description,
                value=source.current(row),
                default=row.default,
                choices=[Choice(value=choice, label=row.display(choice)) for choice in row.choices],
                allow_custom=row.allow_custom,
                secret=row.secret,
                note=row.note,
                action=row.key in menu.actions,
                menu=row.key in menu.menus,
                button=row.button,
            )
            for row in source.rows()
        ],
    )


def _row(menu: SettingsMenu, key: str) -> FieldRow:
    row = next((row for row in menu.source.rows() if row.key == key), None)
    if row is None:
        raise LookupError(f'{menu.source.title} has no setting {key!r}.')
    return row


async def set_row(menu: SettingsMenu, *, path: Sequence[str], key: str, value: str | None) -> list[str]:
    """Set a row as its menu does: empty text resets it, and a value the row rejects raises `ValueError`.

    The menu, and each on the way to it, is open for the edit: its `on_open` runs first and its `on_close` after.
    """
    return await _edit_open(menu, path, partial(_set_row, key=key, value=value))


async def _set_row(menu: SettingsMenu, *, key: str, value: str | None) -> list[str]:
    if key in menu.menus:
        raise LookupError(f'{menu.source.title}: {key!r} opens a menu; it takes no value.')
    row = await to_thread.run_sync(_row, menu, key)
    text = (value or '').strip()
    if not text:
        return [await to_thread.run_sync(menu.source.reset, row)]
    if (problem := await to_thread.run_sync(menu.source.problem, row, text)) is not None:
        raise ValueError(problem)
    return [await to_thread.run_sync(menu.source.apply, row, text)]


async def run_action(menu: SettingsMenu, *, path: Sequence[str], key: str, dialogs: Dialogs, owner: str) -> list[str]:
    """Run a row's action, asking through `dialogs`; `owner`, the plugin or `/command`, names the menu in errors.

    The menu, and each on the way to it, is open for the action, as for `set_row`.
    """
    return await _edit_open(menu, path, partial(_run_action, key=key, dialogs=dialogs, owner=owner))


async def _run_action(menu: SettingsMenu, *, key: str, dialogs: Dialogs, owner: str) -> list[str]:
    action = menu.actions.get(key)
    if action is None:
        raise LookupError(f'{owner} has no action {key!r}.')
    return list(await action(dialogs))
