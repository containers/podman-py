"""PodmanResource manager subclassed for Images."""

import builtins
import io
import json
import logging
import os
import urllib.parse
from typing import Any, Literal
from collections.abc import Iterator, Mapping, Generator
from contextlib import nullcontext
from pathlib import Path
import requests

from podman import api
from podman.api.auth_file import find_registry_auth
from podman.api.parse_utils import parse_repository
from podman.domain.images import Image
from podman.domain.images_build import BuildMixin
from podman.domain.json_stream import json_stream
from podman.domain.manager import Manager
from podman.domain.manifests import ManifestsManager
from podman.domain.registry_data import RegistryData
from podman.errors import APIError, ImageNotFound, NotFound, PodmanError

try:
    from rich.progress import (
        Progress,
        TextColumn,
        BarColumn,
        TaskProgressColumn,
        TimeRemainingColumn,
    )
except (ImportError, ModuleNotFoundError):
    Progress = None

logger = logging.getLogger("podman.images")


def _extract_registry(repository: str) -> str | None:
    """Extract registry URL from repository reference.

    This helper uses a simple heuristic: the first component is treated as a
    registry only if it contains a '.' (domain) or ':' (port). Single-label
    registry hostnames (e.g., 'my_private_reg/image') are not recognized by
    this heuristic and will return None. For such registries, explicit daemon-side
    authentication configuration may be needed.

    Args:
        repository: Image repository reference (e.g., "quay.io/fedora", "docker.io/library/alpine")

    Returns:
        Normalized registry identifier or None if not extractable
        (e.g., for local images, implicit docker.io without explicit registry,
        or single-label registry hostnames)
    """
    # Split on '/' to find registry
    parts = repository.split('/')
    if len(parts) <= 1:
        # No registry specified, likely implicit docker.io or local
        return None
    if '.' not in parts[0] and ':' not in parts[0]:
        # First part doesn't look like a registry (no domain or port)
        return None
    # First part is likely the registry
    # Normalize it to canonical form for consistent credential lookup
    return api.normalize_registry(parts[0])


def _resolve_auth_config(
    repository: str,
    auth_config: dict[str, str] | None,
    api_client,
) -> dict[str, str] | None:
    """Resolve authentication configuration for an image operation.

    This helper deduplicates the credential lookup logic used by pull and push.
    Precedence: explicit credentials, then credentials stored by login(), then
    auth files (REGISTRY_AUTH_FILE or the default containers auth.json locations).

    Args:
        repository: Image repository reference
        auth_config: Explicit credentials provided by caller (takes precedence)
        api_client: APIClient instance for accessing stored credentials

    Returns:
        Auth configuration dict or None if no credentials are available
    """
    # Explicit credentials always take precedence
    if auth_config is not None:
        return auth_config

    # Try to use stored credentials for the image's registry
    registry = _extract_registry(repository)
    if registry:
        stored_auth = api_client.get_registry_auth()
        if registry in stored_auth:
            return stored_auth[registry]

        # Fall back to REGISTRY_AUTH_FILE / default containers auth files
        return find_registry_auth(registry)

    # No credentials available
    return None


class ImagesManager(BuildMixin, Manager):
    """Specialized Manager for Image resources."""

    @property
    def resource(self):
        """Type[podman.domain.images.Image]: prepare_model() will create Image classes."""
        return Image

    def exists(self, key: str) -> bool:
        """Return true when image exists."""
        key = urllib.parse.quote_plus(key)
        response = self.api.get(f"/images/{key}/exists")
        return response.ok

    def list(self, **kwargs) -> builtins.list[Image]:
        """Report on images.

        Keyword Args:
            name (str) – Only show images belonging to the repository name
            all (bool) – Show intermediate image layers. By default, these are filtered out.
            filters (Mapping[str, str | list[str]]) – Filters to be used on the image list.
                Available filters:

                - dangling (bool)
                - label (str | list[str]): format either "key" or "key=value"

        Raises:
            APIError: when service returns an error
        """
        filters = kwargs.get("filters", {}).copy()
        if name := kwargs.get("name"):
            filters["reference"] = name

        params = {
            "all": kwargs.get("all"),
            "filters": api.prepare_filters(filters=filters),
        }
        response = self.api.get("/images/json", params=params)
        if response.status_code == requests.codes.not_found:
            return []
        response.raise_for_status()

        return [self.prepare_model(attrs=i) for i in response.json()]

    # pylint is flagging 'name' here vs. 'key' parameter in super.get()
    def get(self, name: str) -> Image:  # pylint: disable=arguments-differ,arguments-renamed
        """Returns an image by name or id.

        Args:
            name: Image id or name for which to search

        Raises:
            ImageNotFound: when image does not exist
            APIError: when service returns an error
        """
        name = urllib.parse.quote_plus(name)
        response = self.api.get(f"/images/{name}/json")
        response.raise_for_status(not_found=ImageNotFound)

        return self.prepare_model(response.json())

    def get_registry_data(
        self,
        name: str,
        auth_config: Mapping[str, str] | None = None,
    ) -> RegistryData:
        """Returns registry data for an image.

        Provided for compatibility

        Args:
            name: Image name
            auth_config: Override configured credentials. Keys username and password are required.

        Raises:
            ImageNotFound: when image is not found in the registry
            APIError: when service returns an error
        """
        try:
            manifest = ManifestsManager(client=self.client).get(name, auth_config=auth_config)
        except NotFound as e:
            raise ImageNotFound(e.args[0], response=e.response, explanation=e.explanation) from e

        return RegistryData(
            image_name=name,
            attrs=manifest.attrs,
            client=self.client,
            collection=self,
        )

    def load(
        self, data: bytes | None = None, file_path: os.PathLike | None = None
    ) -> Generator[Image, None, None]:
        """Restore an image previously saved.

        Args:
            data: Image to be loaded in tarball format.
            file_path: Path of the Tarball.
                       It works with both str and Path-like objects

        Raises:
            APIError: When service returns an error.
            PodmanError: When the arguments are not set correctly.
        """
        # TODO fix podman swagger cannot use this header!
        # headers = {"Content-type": "application/x-www-form-urlencoded"}

        # Check that exactly one of the data or file_path is provided
        if not data and not file_path:
            raise PodmanError("The 'data' or 'file_path' parameter should be set.")

        if data and file_path:
            raise PodmanError(
                "Only one parameter should be set from 'data' and 'file_path' parameters."
            )

        def _generator(body: dict) -> Generator[Image, None, None]:
            # Iterate and yield images from response body
            for item in body["Names"]:
                yield self.get(item)

        with Path(file_path).open("rb") if file_path else io.BytesIO(data) as stream:
            response = self.api.post(
                "/images/load", data=stream, headers={"Content-type": "application/x-tar"}
            )
            response.raise_for_status()
            return _generator(response.json())

    def import_image(
        self,
        *,
        data: bytes | None = None,
        file_path: os.PathLike | None = None,
        url: str | None = None,
        reference: str | None = None,
        message: str | None = None,
        changes: builtins.list[str] | None = None,
        os_: str | None = None,
        architecture: str | None = None,
        variant: str | None = None,
    ) -> "Image":
        """Import a tarball as an image (equivalent of 'podman import').

        Keyword Args:
            file_path: Path to the tarball to import.
            data: tarball raw data (bytes)
            url: Url to the tarball to import.
            reference: Optional reference for the new image (e.g. 'myimage:latest').
            message: Optional commit message.
            changes: Optional list of Dockerfile-style instructions
                     (e.g. ['CMD /bin/bash', 'ENV FOO=bar']).
            os_: Optional target os.
            architecture: Optional architecture the image is for.
            variant: Optional architecture variant the image is for..

        Returns:
            An Image object for the newly imported image.

        Raises:
            APIError: when service returns an error.
            PodmanError: when not exactly one of data, file_path, url is set.
            ValueError: empty data, or unsupported URL scheme.

        """
        # Check that exactly one of the data or file_path is provided
        sources = {"data": data, "file_path": file_path, "url": url}
        provided = {k: v for k, v in sources.items() if v is not None}
        if len(provided) != 1:
            raise PodmanError(
                "Exactly one parameter should be set from 'data', 'file_path' and 'url' parameters."
            )
        name, value = next(iter(provided.items()))
        if value in ("", b""):
            raise ValueError(f"Empty {name} was given")

        # Check if url given it is supported
        if url:
            uri = urllib.parse.urlparse(url)
            supported_schemes = ["http", "https"]
            if uri.scheme not in supported_schemes:
                raise ValueError(f"The scheme '{uri.scheme}' must be one of {supported_schemes}")

        # Set the parameters
        params = {}
        if reference:
            params["reference"] = reference
        if message:
            params["message"] = message
        if changes:
            params["changes"] = changes  # requests sends repeated keys as a list
        if url:
            params["url"] = url
        if os_:
            params["OS"] = os_
        if architecture:
            params["Architecture"] = architecture
        if variant:
            params["Variant"] = variant

        # Get either from file or from raw data and post it
        def post_data_cm():
            if file_path:
                return Path(file_path).open("rb")
            elif data:
                return io.BytesIO(data)
            else:
                return nullcontext()

        with post_data_cm() as post_data:
            response = self.api.post(
                "/images/import",
                params=params,
                data=post_data,
                headers={"Content-Type": "application/x-tar"},
            )
            response.raise_for_status()

            body = response.json()
            image_id = body.get("Id")

            if image_id is None:
                raise APIError(
                    response.url, response=response, explanation="No image id was returned"
                )

        return self.get(image_id)

    def prune(
        self,
        all: bool | None = False,  # pylint: disable=redefined-builtin
        external: bool | None = False,
        filters: Mapping[str, Any] | None = None,
    ) -> dict[Literal["ImagesDeleted", "SpaceReclaimed"], Any]:
        """Delete unused images.

        The Untagged keys will always be "".

        Args:
            all: Remove all images not in use by containers, not just dangling ones.
            external: Remove images even when they are used by external containers
            (e.g, by build containers).
            filters: Qualify Images to prune. Available filters:

                - dangling (bool): when true, only delete unused and untagged images.
                - label: (dict): filter by label.
                         Examples:
                         filters={"label": {"key": "value"}}
                         filters={"label!": {"key": "value"}}
                - until (str): Delete images older than this timestamp.

        Raises:
            APIError: when service returns an error
        """

        params = {
            "all": all,
            "external": external,
            "filters": api.prepare_filters(filters),
        }

        response = self.api.post("/images/prune", params=params)
        response.raise_for_status()

        deleted: builtins.list[dict[str, str]] = []
        error: builtins.list[str] = []
        reclaimed: int = 0
        # If the prune doesn't remove images, the API returns "null"
        # and it's interpreted as None (NoneType)
        # so the for loop throws "TypeError: 'NoneType' object is not iterable".
        # The below if condition fixes this issue.
        if response.json() is not None:
            for element in response.json():
                if "Err" in element and element["Err"] is not None:
                    error.append(element["Err"])
                else:
                    reclaimed += element["Size"]
                    deleted.append(
                        {
                            "Deleted": element["Id"],
                            "Untagged": "",
                        }
                    )
        if len(error) > 0:
            raise APIError(response.url, response=response, explanation="; ".join(error))

        return {
            "ImagesDeleted": deleted,
            "SpaceReclaimed": reclaimed,
        }

    def prune_builds(self) -> dict[Literal["CachesDeleted", "SpaceReclaimed"], Any]:
        """Delete builder cache.

        Method included to complete API, the operation always returns empty
            CacheDeleted and zero SpaceReclaimed.
        """
        return {"CachesDeleted": [], "SpaceReclaimed": 0}

    def push(
        self, repository: str, tag: str | None = None, **kwargs
    ) -> str | Iterator[str | dict[str, Any]]:
        """Push Image or repository to the registry.

        Args:
            repository: Target repository for push
            tag: Tag to push, if given

        Keyword Args:
            auth_config (Mapping[str, str]: Override configured credentials. Must include
                username and password keys.
            decode (bool): return data from server as dict[str, Any]. Ignored unless stream=True.
            destination (str): alternate destination for image. (Podman only)
            stream (bool): return output as blocking generator. Default: False.
            tlsVerify (bool): Require TLS verification.
            format (str): Manifest type (oci, v2s1, or v2s2) to use when pushing an image.
                Default is manifest type of source, with fallbacks.

        Raises:
            APIError: when service returns an error
        """
        auth_config = _resolve_auth_config(
            repository,
            kwargs.get("auth_config"),
            self.api,
        )

        headers = {
            # A base64url-encoded auth configuration
            "X-Registry-Auth": api.encode_auth_header(auth_config) if auth_config else ""
        }

        params = {
            "destination": kwargs.get("destination"),
            "tlsVerify": kwargs.get("tlsVerify"),
            "format": kwargs.get("format"),
        }

        stream = kwargs.get("stream", False)
        decode = kwargs.get("decode", False)

        name = f'{repository}:{tag}' if tag else repository
        name = urllib.parse.quote_plus(name)
        response = self.api.post(
            f"/images/{name}/push", params=params, stream=stream, headers=headers
        )
        response.raise_for_status(not_found=ImageNotFound)

        tag_count = 0 if tag is None else 1
        body = [
            {
                "status": f"Pushing repository {repository} ({tag_count} tags)",
            },
            {
                "status": "Pushing",
                "progressDetail": {},
                "id": repository,
            },
        ]

        if stream:
            return self._push_helper(decode, body)

        with io.StringIO() as buffer:
            for entry in body:
                buffer.write(json.dumps(entry) + "\n")
            return buffer.getvalue()

    @staticmethod
    def _push_helper(
        decode: bool, body: builtins.list[dict[str, Any]]
    ) -> Iterator[str | dict[str, Any]]:
        """Helper needed to allow push() to return either a generator or a str."""
        for entry in body:
            if decode:
                yield entry
            else:
                yield json.dumps(entry)

    # pylint: disable=too-many-locals,too-many-branches,too-many-statements
    def pull(
        self,
        repository: str,
        tag: str | None = None,
        all_tags: bool = False,
        **kwargs,
    ) -> Image | builtins.list[Image] | Iterator[str]:
        """Request Podman service to pull image(s) from repository.

        Args:
            repository: Repository to pull from
            tag: Image tag to pull. Default: "latest".
            all_tags: pull all image tags from repository.

        Keyword Args:
            auth_config (Mapping[str, str]) – Override the credentials that are found in the
                config for this request. auth_config should contain the username and password
                keys to be valid.
            compatMode (bool) – Return the same JSON payload as the Docker-compat endpoint.
                Default: True.
            decode (bool) – Decode the JSON data from the server into dicts.
                Only applies with ``stream=True``
            platform (str) – Platform in the format os[/arch[/variant]]
            policy (str) - Pull policy. "always" (default), "missing", "never", "newer"
            progress_bar (bool) - Display a progress bar with the image pull progress (uses
                the compat endpoint). Default: False
            tls_verify (bool) - Require TLS verification. Default: True.
            stream (bool) - When True, the pull progress will be published as received.
                Default: False.

        Returns:
            When stream is True, return a generator publishing the service pull progress.
            If all_tags is True, return list of Image's rather than Image pulled.

        Raises:
            APIError: when service returns an error
        """
        if tag is None or len(tag) == 0:
            repository, parsed_tag = parse_repository(repository)
            if parsed_tag is not None:
                tag = parsed_tag
            else:
                tag = "latest"

        auth_config = _resolve_auth_config(
            repository,
            kwargs.get("auth_config"),
            self.api,
        )

        headers = {
            # A base64url-encoded auth configuration
            "X-Registry-Auth": api.encode_auth_header(auth_config) if auth_config else ""
        }

        params = {
            "policy": kwargs.get("policy", "always"),
            "reference": repository,
            "tlsVerify": kwargs.get("tls_verify", True),
            "compatMode": kwargs.get("compatMode", True),
        }

        if all_tags:
            params["allTags"] = True
        elif tag.startswith("sha256:") or tag.startswith("sha512:"):
            params["reference"] = f"{repository}@{tag}"
        elif tag.startswith("@"):
            params["reference"] = f"{repository}{tag}"
        else:
            params["reference"] = f"{repository}:{tag}"

        # Check if "platform" in kwargs AND it has value.
        if "platform" in kwargs and kwargs["platform"]:
            tokens = kwargs.get("platform").split("/")
            if 1 < len(tokens) > 3:
                raise ValueError(f'\'{kwargs.get("platform")}\' is not a legal platform.')

            params["OS"] = tokens[0]
            if len(tokens) > 1:
                params["Arch"] = tokens[1]
            if len(tokens) > 2:
                params["Variant"] = tokens[2]

        stream = kwargs.get("stream", False)
        # if the user wants a progress bar, we need to use the compat endpoint
        # so set that to true as well as stream so we can parse that output for the
        # progress bar
        progress_bar = kwargs.get("progress_bar", False)
        if progress_bar:
            if Progress is None:
                raise ModuleNotFoundError('progress_bar requires \'rich.progress\' module')
            params["compatMode"] = True
            stream = True

        if not params["compatMode"] and not stream:
            params["quiet"] = True

        response = self.api.post("/images/pull", params=params, stream=stream, headers=headers)
        response.raise_for_status(not_found=ImageNotFound)

        if progress_bar:
            tasks = {}
            print("Pulling", params["reference"])
            progress = Progress(
                TextColumn("[progress.description]{task.description}"),
                BarColumn(complete_style="default", finished_style="green"),
                TaskProgressColumn(),
                TimeRemainingColumn(),
            )
            with progress:
                for line in response.iter_lines():
                    decoded_line = json.loads(line.decode('utf-8'))
                    self.__show_progress_bar(decoded_line, progress, tasks)
            return None

        if stream:
            return self._stream_helper(response, decode=kwargs.get("decode"))

        for item in reversed(list(response.iter_lines())):
            obj = json.loads(item)
            if all_tags and "images" in obj:
                images: builtins.list[Image] = []
                for name in obj["images"]:
                    images.append(self.get(name))
                return images

            if "id" in obj:
                return self.get(obj["id"])
        return self.resource()

    def __show_progress_bar(self, line, progress, tasks):
        completed = False
        if line['status'] == 'Download complete':
            description = f'[green][Download complete  {line["id"]}]'
            completed = True
        elif line['status'] == 'Downloading':
            description = f'[bold][Downloading {line["id"]}]'
        else:
            # skip other statuses
            return

        task_id = line["id"]
        if task_id not in tasks.keys():
            if completed:
                # some layers are really small that they download immediately without showing
                # anything as Downloading in the stream.
                # For that case, show a completed progress bar
                tasks[task_id] = progress.add_task(description, total=100, completed=100)
            else:
                tasks[task_id] = progress.add_task(
                    description, total=line['progressDetail']['total']
                )
        else:
            if completed:
                # due to the stream, the Download complete output can happen before the Downloading
                # bar outputs the 100%. So when we detect that the download is in fact complete,
                # update the progress bar to show 100%
                progress.update(tasks[task_id], description=description, total=100, completed=100)
            else:
                progress.update(tasks[task_id], completed=line['progressDetail']['current'])

    def remove(
        self,
        image: Image | str,
        force: bool | None = None,
        noprune: bool = False,  # pylint: disable=unused-argument
    ) -> builtins.list[dict[Literal["Deleted", "Untagged", "Errors", "ExitCode"], str | int]]:
        """Delete image from Podman service.

        Args:
            image: Name or Id of Image to remove
            force: Delete Image even if in use
            noprune: Ignored.

        Raises:
            ImageNotFound: when image does not exist
            APIError: when service returns an error
        """
        if isinstance(image, Image):
            image = image.id

        response = self.api.delete(f"/images/{image}", params={"force": force})
        response.raise_for_status(not_found=ImageNotFound)

        body = response.json()
        results: builtins.list[dict[str, int | str]] = []
        for key in ("Deleted", "Untagged", "Errors"):
            if key in body:
                for element in body[key]:
                    results.append({key: element})
        results.append({"ExitCode": body["ExitCode"]})
        return results

    def search(self, term: str, **kwargs) -> builtins.list[dict[str, Any]]:
        """Search Images on registries.

        Args:
            term: Used to target Image results.

        Keyword Args:
            filters (Mapping[str, list[str]): Refine results of search. Available filters:

                - is-automated (bool): Image build is automated.
                - is-official (bool): Image build is owned by product provider.
                - stars (int): Image has at least this number of stars.

            noTrunc (bool): Do not truncate any result string. Default: True.
            limit (int): Maximum number of results.
            listTags (bool): list the available tags in the repository. Default: False

        Raises:
            APIError: when service returns an error
        """
        params = {
            "filters": api.prepare_filters(kwargs.get("filters")),
            "limit": kwargs.get("limit"),
            "noTrunc": True,
            "term": [term],
        }

        if "listTags" in kwargs:
            params["listTags"] = kwargs.get("listTags")

        response = self.api.get("/images/search", params=params)
        response.raise_for_status(not_found=ImageNotFound)
        return response.json()

    def scp(
        self,
        source: str,
        dest: str | None = None,
        quiet: bool | None = False,
    ) -> str:
        """Securely copy images between hosts.

        Args:
            source: source connection/image
            dest: destination connection/image
            quiet: do not print save/load output, only the image

        Returns:
            A string containing the loaded image

        Raises:
            APIError: when service returns an error
        """
        params = {"quiet": quiet}
        if dest is not None:
            params["destination"] = dest

        response = self.api.post(f"/images/scp/{source}", params=params)
        response.raise_for_status()
        return response.json()

    def _stream_helper(self, response, decode=False):
        """Generator for data coming from a chunked-encoded HTTP response."""

        if response.raw._fp.chunked:
            if decode:
                yield from json_stream(self._stream_helper(response, False))
            else:
                reader = response.raw
                while not reader.closed:
                    # this read call will block until we get a chunk
                    data = reader.read(1)
                    if not data:
                        break
                    if reader._fp.chunk_left:
                        data += reader.read(reader._fp.chunk_left)
                    try:
                        data_dictionary = json.loads(data)
                    except json.JSONDecodeError as e:
                        self._stream_error_helper("Service returned invalid JSON", e.msg)
                    except UnicodeDecodeError as e:
                        self._stream_error_helper("Service returned wrongly encoded data", e.msg)
                    error = data_dictionary.get("error")
                    if error:
                        self._stream_error_helper(
                            "Service returned an error after streaming started", error
                        )
                    yield data
        else:
            # Response isn't chunked, meaning we probably
            # encountered an error immediately
            yield self._result(response, json=decode)

    def _stream_error_helper(self, message, explanation):
        """Helper to handle errors after streaming started."""
        error_response = requests.Response()
        error_response.status_code = 500
        error_response.reason = "Internal Server Error"
        raise APIError(
            message,
            response=error_response,
            explanation=explanation,
        )
