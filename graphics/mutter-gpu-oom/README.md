# Cogl GPU allocation failure recovery

Public source only. Parent: the complete existing 23-file Mutter48.7 custom cohort. One candidate file changes: preflight vertex and index stores before flushing/drawing. GPU buffers without successfully uploaded storage skip that draw; no empty data is created, no CPU rendering fallback or GL API replacement is introduced. Mesa independently limits unused UK10.6 buffer cache and rejects NULL client vertex bases. All earlier source overlays remain byte-identical. No kernel, partition, DT or firmware changes.

Builds in a new server directory using cached official sources and SDK. The staged prefix stays identical for coherent runtime binding. Official ABI comparison and physical validation remain mandatory.
