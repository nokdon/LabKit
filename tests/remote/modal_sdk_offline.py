"""Exercise the installed, pinned SDK's existing-image loader using an in-memory RPC stub."""

import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def main():
    with tempfile.TemporaryDirectory() as folder:
        # Import the SDK only after isolating its config path. Credentials are unnecessary.
        os.environ["MODAL_CONFIG_PATH"] = str(Path(folder) / "empty.toml")
        import modal
        from modal._utils.async_utils import synchronizer
        from modal.app import _App
        from modal.client import _Client
        from modal_proto import api_pb2
        from labkit.modal_sdk import Provider

        calls = []
        p = dict(
            app_name="test",
            app_id="ap-000",
            volume_name="data",
            volume_id="vo-000",
            image_id="im-000",
            environment="test",
        )

        class Stub:
            async def ImageFromId(self, request):
                calls.append(("ImageFromId", request.image_id))
                if request.image_id != "im-000":
                    raise LookupError("offline fixture has no such image")
                return api_pb2.ImageFromIdResponse(image_id=request.image_id)

            def __getattr__(self, name):
                raise AssertionError(f"unexpected SDK RPC {name}")

        client = SimpleNamespace(_stub=Stub(), _snapshotted=False)
        app = synchronizer._translate_out(
            _App._new_remote("test", "ap-000", "test", client)
        )
        volume = SimpleNamespace(hydrate=lambda: SimpleNamespace(object_id="vo-000"))
        with (
            patch.object(
                _Client,
                "from_env",
                side_effect=AssertionError("unexpected provider connection"),
            ),
            patch.object(modal.App, "lookup", return_value=app),
            patch.object(modal.Volume, "from_name", return_value=volume),
        ):
            assert Provider(p).image.object_id == "im-000"
            try:
                Provider({**p, "image_id": "im-missing"})
            except LookupError:
                pass
            else:
                raise AssertionError("missing image was accepted")
        assert calls == [("ImageFromId", "im-000"), ("ImageFromId", "im-missing")], (
            calls
        )
        print(
            "Pinned Modal SDK checked both image identities using ImageFromId only. No billing RPC issued."
        )


if __name__ == "__main__":
    main()
