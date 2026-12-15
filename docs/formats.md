# Archive and interchange formats

These readers work on bytes already authorized by the caller. Their observations identify the fields they could inspect. A structural observation does not verify rendering, geometry topology, or every byte of a source.

| Format | Discover | Inspect and extract | Selector |
| --- | --- | --- | --- |
| ZIP | Member names and count | Member type and declared sizes from the directory | `{"member":"notes/sample.txt"}` |
| TAR, TAR.GZ, TGZ | Member names and count | Member type and declared sizes from the headers | `{"member":"notes/sample.txt"}` |
| EPUB | Package title and spine length | XHTML chapter map or extracted paragraph | `{"chapter":1,"paragraph":2}` |
| glTF 2.0, GLB 2.0 | JSON metadata and object counts | The same metadata or one field, such as mesh count | `{"field":"meshes"}` |
| OBJ, STL | Vertex bounds, face or triangle count | The same geometry metadata or one field | `{"field":"bounds"}` |
| PSD, XCF | Dimensions and other file header fields | The same header data or one field | `{"field":"width"}` |
| RTF | Count of basic extracted paragraphs | Text of a basic paragraph | `{"paragraph":2}` |
| YAML | Top-level container shape or scalar | Mapping keys, sequence size, or scalar at a pointer | `{"pointer":"/invoice/total"}` |
| XML | Root name and element count | Element name, attributes, and direct text in preorder | `{"element":2}` |
| 7z | Version and next-header location, size, and encoding flag | The same checksum-checked header facts or one field | `{"field":"next_header_bytes"}` |

Use `python -m pip install '.[formats]'` for YAML. PyYAML runs only on that path. Mappings require unique scalar keys, and scalars are returned as strings. Aliases, anchors, explicit tags, and multiple documents are rejected. XML accepts UTF-8 and rejects document type and entity declarations.

## Limits

- Input is limited to 16 MiB. ZIP and TAR allow up to 256 members and 8 MiB per member. ZIP directory size is limited to 512 KiB and declared expansion to 32 MiB. Compressed TAR expands in memory to at most 16 MiB. Archive members are never written to disk. Absolute names, dot segments, duplicate names, links, special members, and encrypted ZIP entries are rejected. ZIP64 and split ZIP are unsupported. ZIP and TAR observations report directory facts without decoding member content.
- EPUB uses one package document and XHTML spine entries. Only the package, container, and selected XHTML chapter are read. Relative references must remain inside the archive. CSS styles, scripts, fonts, embedded images, DRM, and external resources are outside the reader's scope. Chapter and paragraph numbers are one-based.
- 7z validates the start header and next-header checksums within bounds. It does not decode member names or payloads. The observation remains header-only even when the next header is uncompressed.
- PSD and XCF report header fields. Layer, pixel, and preview extraction are unavailable. glTF and GLB do not resolve buffers, images, or URI references. OBJ and STL bounds are reported in source coordinates. Materials, units, and geometry validity beyond basic parsing are not inferred.
- RTF accepts a limited RTF 1 subset, including basic formatting controls, Windows-1252 escapes, and supported Unicode escapes. Unknown controls and binary destinations are rejected. Common metadata and object groups are skipped. Page layout is not reproduced.
- Structured text is limited to 1 MiB. XML and YAML allow up to 4,096 nodes and 32 levels. Selected textual values have an 8,192-character limit. These limits apply before the caller's observation budget.
