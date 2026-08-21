# @dcomp/component for Node.js

This is the vendored DComp 0.2.0 Node component SDK. It implements the
component-facing `DCOMP_IN_*` and `DCOMP_OUT_*` Unix-socket contract and is
kept as a local package until `@dcomp/component` is published.

The authoritative source is `sdk/node` in the DComp repository. Cyclo imports
this package through its normal `@dcomp/component` package name. The vendored
source was taken from DComp commit
`7c9e9ef534e70465b08bb49d37415dffa6087ad9`.
