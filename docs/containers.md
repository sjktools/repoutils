# Publishing a container image

The `ghcr-push` composite action pushes a container image that an earlier job built and tested to the GitHub Container Registry (`ghcr.io`).
It pushes that image rather than building it again, so the image in the registry is the image that passed the tests.

## The workflow

The job that builds and tests the image saves it with `docker save`, and uploads the archive as an artifact.
A later job pushes it with the action:

```yaml
  build:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v7.0.1
        with:
          persist-credentials: false
      - run: docker build --tag myapp:ci .
      - run: docker run --rm myapp:ci pytest
      - run: docker save --output "$RUNNER_TEMP/image.tar" myapp:ci
      - uses: actions/upload-artifact@v7.0.2
        with:
          name: image
          path: ${{ runner.temp }}/image.tar

  push:
    needs: build
    if: github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/tags/v')
    runs-on: ubuntu-latest
    permissions:
      packages: write
    outputs:
      image: ${{ steps.push.outputs.ref }}
    steps:
      - name: Push the image
        id: push
        uses: sjktools/repoutils/.github/actions/ghcr-push@v<version>
        with:
          artifact: image
          archive: image.tar
          sha-prefix: sha-
          extra-tag: ${{ github.ref_type == 'tag' && github.ref_name || '' }}
```

A deploy job can then pull `${{ needs.push.outputs.image }}`, which names the image by its digest.
That digest names exactly the image that the action pushed, even if a later run moves `latest`.

## What the action does

The action takes these steps:

1. It checks its inputs.
   The image must be a name on `ghcr.io` that Docker accepts, in lowercase, with no tag or digest, and each tag must be one that Docker accepts.
2. With `artifact`, it downloads the artifact and loads the archive in it with `docker load`.
3. It logs in to `ghcr.io` with `docker/login-action`, as `github.actor`, with the `token` input.
4. It tags the local image with each tag, and pushes each tag.
5. It takes the digest that the registry gave for each push, and fails unless every tag has the same `sha256` digest.
   It never reads a tag back, as another run could move that tag between the push and the read.

It pushes these tags:

- The commit (the `sha` input, by default `github.sha`), after the `sha-prefix` input.
- `latest`, unless the `latest` input is `false`.
- The `extra-tag` input, unless it is empty.

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `image` | `ghcr.io/<owner>/<repository>`, in lowercase | The name of the image on `ghcr.io`, without a tag. |
| `local-image` | The one image in the archive | The local image to push. Give it when there is no artifact, or when the archive holds more than one image. |
| `artifact` | None | The artifact that holds the archive from `docker save`. |
| `archive` | The name of the artifact with `.tar` | The file name of the archive in the artifact. |
| `run-id` | This run | The workflow run that uploaded the artifact. With another run, the job also needs the Actions `read` permission. |
| `sha` | `github.sha` | The commit to tag the image with. |
| `sha-prefix` | None | A prefix for the tag of the commit, such as `sha-`. |
| `latest` | `true` | `true` to also push `latest`, or `false`. |
| `extra-tag` | None | Another tag to push, such as the version of a `v*` tag. |
| `token` | `github.token` | The token to log in with. It needs the Packages `write` permission. |

The action needs either `local-image` or `artifact`.

## Outputs

| Output | Description |
| --- | --- |
| `digest` | The digest that the registry stored, such as `sha256:<hex>`. |
| `ref` | The name of the image with its digest, `<image>@sha256:<hex>`. |
| `tags` | The tags that the action pushed, one per line, each as `<image>:<tag>`. |
