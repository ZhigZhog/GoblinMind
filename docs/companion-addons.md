# GoblinMind companion addons

Install a companion as its own folder under `Interface/AddOns/`, alongside
GoblinMind. Its TOC must declare `## Dependencies: GoblinMind` so the host
loads first. For WoW Forever, use `## Interface: 16001`. Register at addon
startup, before Settings is first opened; registering Tuning rows after
Settings has built its controls is not supported by v1.

Inside the companion, `...` supplies the companion's own name and namespace.
Use `local GM = _G.GoblinMind` to access the host. Use only the public v1
surface below. Don't access sibling packages, private host tables, or
SavedVariables directly. Names should be unique: namespace the module id,
slash aliases, Tuning keys, and display text that might collide. This is a
compatibility contract, not a Lua sandbox.

## Register and check compatibility

`GM.Module.API_VERSION` is an integer independent of the release version
and the emitted-data schema. Set `apiVersion = 1` on a companion written for
v1; don't copy the host's value into the spec. Only exact matches are
supported. Breaking contract changes increase the integer; compatible
changes do not. Unversioned registration is a legacy path for built-in
packages, not a supported companion call.

```lua
local GM = _G.GoblinMind
if not (GM and GM.Module and GM.Module.API_VERSION) then
    if GM and GM.Print then GM.Print("This companion requires module API version 1.") end
    return
end

local spec, reason = GM.Module.Register({
    apiVersion = 1,
    id = "myaddon.hello",
    tab = false,
    commands = {
        { "myaddonhello", function() GM.Print(GM.L("Hello from MyAddon.")) end },
    },
    locale = { ["Hello from MyAddon."] = "Hello from MyAddon." },
})
if not spec then return end  -- The host has already explained the refusal.
```

`Register(spec)` returns the registered spec on success. An unsupported or
invalid declared version returns `nil, "api_version_mismatch"` and warns
with the module id, requested version, and supported version. No part of
that registration reaches the host: no view, tab, command, option, tooltip,
locale, or init. This does not promise rollback for arbitrary errors in
otherwise compatible specs or callbacks. Don't modify the spec after passing
it in. The availability check prevents older, unversioned hosts from
silently ignoring the declaration.

## Public v1 surface

The **name** column is the complete list of callable helpers and values
under `GM` and top-level fields accepted by this contract. Host adapters
are not direct entry points: declare extensions in `Register` rather than
calling `GM.Cmd`, the option or tooltip registries, or `GM.RegisterLocale`.

| Kind | Name | Contract |
| --- | --- | --- |
| Function | `GM.Module.Register` | `Register(spec)` as described above. |
| Function | `GM.View.Switch` | `Switch(id)` shows your own registered view through the normal window rules. |
| Function | `GM.Options.TuningValue` | `TuningValue(key)` returns your registered numeric field's value or default. |
| Function | `GM.L` | `L(key)` looks up an English-keyed locale string. |
| Function | `GM.Print` | `Print(...)` writes a GoblinMind chat message. |
| Function | `GM.Widgets.Window` | `Window({ name, title, w, h })` creates a hidden host-styled frame; use a unique frame name and localized title key. |
| Function | `GM.Widgets.FieldLabel` | `FieldLabel(parent, text, x, y, width)` creates a bounded-width label; pass localized text. |
| Value | `GM.Module.API_VERSION` | Read the host API integer; do not assign to it. |
| Spec | `apiVersion` | Required exact API integer for companions. |
| Spec | `id` | Required nonempty, unique module id. |
| Spec | `label` | Tab title; omit it for no tab. |
| Spec | `short` | Compact tab title, defaulting to `label`. |
| Spec | `hint` | Optional tab hover text. |
| Spec | `icon` | Optional icon metadata; the current strip renders text. |
| Spec | `order` | Numeric tab position; lower comes first. Omit for registration order after the low-numbered tabs. |
| Spec | `tab` | `false` suppresses a tab even when there is a label. |
| Spec | `class` | `exclusive` (default), `peer`, `contextual`, or `mode`; see lifecycle below. |
| Spec | `view` | Table of lifecycle callbacks; needed for a working navigation tab. |
| Spec | `commands` | Array of `{names, fn, opts}` entries for the host slash registry. |
| Spec | `options` | Optional `{page, fields, tuning}` for Settings. |
| Spec | `tooltips` | Provider function or array of provider functions. |
| Spec | `locale` | Map of English keys to localized strings. |
| Spec | `localeId` | Locale code for that map; defaults to `enUS`. |
| Spec | `init` | Optional no-argument function, run when the host init handler is ready; may run during registration. |

### Tab and view lifecycle

Supply `Show()`, `Hide()` and `IsShown()` for a window; `Toggle()` is
optional. If needed, define `Prepare()`, pure `Data()`, and
`Refresh(vm)` for refresh through the host. The host hides other exclusive
views when switching; peers can coexist when navigating to a peer,
contextual views are not hidden by switches, and mode destinations do not
disturb other views. The tab strip paints tab metadata as supplied. Keep
labels and hints short; the rest of the view belongs to the companion.

### Slash commands

`names` is a lowercase alias or an array of aliases, without the
`/goblin` prefix. The host calls `fn(arg, msg)` with the trimmed argument
and full command text. In `opts`, `prefix = true` allows arguments, `help`
is the help text and `order` is its numeric order. Prefer distinct aliases
over relying on precedence. Commands run under `/goblin` and
`/goblinmind`.

### Options and Tuning

For ordinary controls set `page = "general"` (the default) and supply a
`fields` array. Rows have `label`, `kind` and optional `col` (1 or 2),
`order`, and `w`. For `kind = "bool"`, `"cycle"`, or `"num"`, supply
`get()` and `set(value)`; numeric values are in display units. A cycle
also supplies `domain` and `display`; an `"action"` supplies `text` and
`run()`. Locally owned state can live in the companion's Lua namespace.

For Tuning, supply a `tuning` array with `key`, `group`, `label`, `min`,
`default`, and `max` for each row. Bounds and default are finite numbers
ordered `min <= default <= max`. The host owns storage and clamps user
edits. Read the value through `GM.Options.TuningValue(key)`.

### Tooltip providers and locale

A provider receives `fn(builder, itemID, stack)` while a tooltip is being
built; `stack` is the Shift-state flag. Use
`builder:AddTextLine(left, right)` or
`builder:AddItemValueLine(left, copper, suffix)` to add lines; leave
unrelated tooltip content alone. The host retains ownership of the builder.

Register the companion's English display keys in `locale` before using
`GM.L`, including Tuning's group and field labels, which Settings looks up
automatically. The host keeps the first registration for a key/locale and
warns if a later registration gives it a different value. The host locale
extractor doesn't scan separately installed companions.

## Try the example

Copy [`examples/GoblinMind_Example/`](../examples/GoblinMind_Example/) into
`Interface/AddOns/` and enable it alongside GoblinMind. It's opt-in source
and isn't included in the main release ZIP. After a reload, open
`/goblin` and click **Companion Example** (**EX** on a compact tab strip),
or run `/goblin companionexample` to open the same view. In
`/goblin options` → **TUNING**, change **Example value**, then reopen the
example to see the new value.
