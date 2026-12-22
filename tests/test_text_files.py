from pathlib import Path

from repoutils import text_files


def test_read_and_write_keep_line_endings_and_utf8(tmp_path: Path) -> None:
    path = tmp_path / "f.txt"
    data = "café\r\nline\nlast\r".encode()
    path.write_bytes(data)
    text = text_files.read(path)
    assert text == "café\r\nline\nlast\r"
    text_files.write(path, text.replace("line", "row"))
    assert path.read_bytes() == data.replace(b"line", b"row")
