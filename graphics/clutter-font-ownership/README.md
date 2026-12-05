# Clutter.Text borrowed-font ownership correction

Actual installed Clutter-16 metadata marks get_font_description() transfer FULL. The exact 48.7 implementation used by the rebuilt Mutter returns the actor's priv->font_desc, and its comment says the actor owns it. The comment lacks an explicit transfer annotation, so introspection infers an owning return. A JavaScript caller can therefore release a font still used by the actor.

The newly introduced numeric observer called this getter in R22/R23. Its font snapshots preceded free(): invalid pointer and a user-space SIGSEGV; ordinary GPU qualification had passed and GPU denial counters stayed unchanged. Removing both unnecessary boxed-font diagnostic getters stopped the reproduced snapshot failure. The user then accepted display/Chinese typing without bounce; 60 samples over 15 seconds kept candidate row68, total keyboard269, key grid201, translation-269.

The C patch changes only the source annotation. patch_gir.py changes exactly the generated method return from full to none, verifies complete XML semantics against that one permitted attribute edit, and preserves every other byte. No C implementation, ELF, kernel, GPU or NV change is intended. Build/installation results must be recorded separately; this README is not proof of deployed metadata.

Primary implementation: https://github.com/GNOME/mutter/blob/48.7/clutter/clutter/pango/clutter-text.c#L5016
