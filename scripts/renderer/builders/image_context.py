"""The context of one image build: the files buildctl reads, each name mapped to its text.

`task_inputs.image_contexts` calls `context_data` for each `image_builder_builds` entry of a
role. The renderer writes the files under `DIR/images/<name>/`, and `derived.content_tag`
hashes them into the tag the image is pushed under.
"""

from pathlib import Path

from renderer.renderer_lib.environment import lookup_render, renderer_env

# What a folder source contributes. A developer's checkout also holds caches and dbt's output,
# and either would move the content tag.
FOLDER_SUFFIXES = frozenset({".py", ".sql", ".yml"})
FOLDER_SKIPPED_DIRS = frozenset({"__pycache__", "dbt_packages", "logs", "target"})


def _folder_files(folder: Path) -> list[Path]:
    """The files of a folder source, as paths relative to it, hidden ones left out."""
    found = []
    for path in folder.rglob("*"):
        relative = path.relative_to(folder)
        if (
            path.is_file()
            and path.suffix in FOLDER_SUFFIXES
            and not any(part.startswith(".") for part in relative.parts)
            and not FOLDER_SKIPPED_DIRS.intersection(relative.parts[:-1])
        ):
            found.append(relative)
    return sorted(found)


def context_data(variables: dict) -> dict[str, str]:
    """The files of a build's context, each file name mapped to its text.

    `image_builder_dockerfile` renders as a template to the file `Dockerfile`, the name
    buildctl looks for. Each `image_builder_context` source renders as a template too, and
    each `image_builder_context_files` source is read as it is, for a file whose braces
    Jinja must not touch. Both map a source path to the file's name in the context, which
    is the path a `COPY` finds it under. Every text ends in one newline, after its trailing
    whitespace is cut. An `image_builder_context_files` source may be a folder: each file
    under it of a `FOLDER_SUFFIXES` type lands under the folder's name in the context.

    Args:
        variables: The build's variables, as `task_inputs.site_variables` returns them.

    Raises:
        ValueError: Two sources write the same file, or a name in the context is hidden.
        jinja2.TemplateError: A template will not render.
    """
    env = renderer_env(Path(variables["role_path"]) / "templates")
    sources = [
        (variables["image_builder_dockerfile"], "Dockerfile", True),
        *((s, d, True) for s, d in sorted(variables["image_builder_context"].items())),
    ]
    for src, dest in sorted(variables["image_builder_context_files"].items()):
        if Path(src).is_dir():
            sources += [
                (f"{src}/{file.as_posix()}", f"{dest}/{file.as_posix()}", False)
                for file in _folder_files(Path(src))
            ]
        else:
            sources.append((src, dest, False))
    data: dict[str, str] = {}
    for src, dest, templated in sources:
        if dest in data:
            raise ValueError(f"two sources write {dest}, {src} among them")
        # promote's `contexts` job hands the render on as an artifact, which drops hidden
        # files, so the `images` job would compute another tag and refuse every promotion.
        if any(part.startswith(".") for part in Path(dest).parts):
            raise ValueError(f"{src} writes the hidden name {dest} in the context")
        path = Path(src)
        text = lookup_render(env, path, variables) if templated else path.read_text()
        data[dest] = f"{text.rstrip()}\n"
    return data
