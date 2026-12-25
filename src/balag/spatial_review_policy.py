"""Frozen delivery admission, separate from numerical or source identities."""

HONEY_IMMERSIVE_INTENT = "3e1422171e5ec33892c59d68291293616d5d927331de0ce7a559f5a16d793a90"
HONEY_REAR_IMAGE_INTENT = "0021c72bbd78bb0b1eda569156ccbc4af8dbba2e56120919a57f78a2aa540c53"
HONEY_REAR_FULL_INTENT = "525201cf194151e2ead4531da998f7c88891cfa3e1f4b8661c5e28b0d5043980"
HONEY_IMMERSIVE_INTENTS = (HONEY_IMMERSIVE_INTENT,HONEY_REAR_IMAGE_INTENT,HONEY_REAR_FULL_INTENT)
TRILOGY_I_PREVIEW_INTENT = "b0ff36f3ba562a8959bfbd704002e82a32058a0422b05ec1068e9d0ef972f585"
TRILOGY_I_PRESENCE_INTENT = "d44cbc191fabc3732833ecfe3fdf7ce37098017da16937a6595b71cf5310616e"
TRILOGY_I_RICHNESS_INTENT = "6c40d8681d32155c552c15cf2f4b86b2e8a09b523ae5f1eb8bbf6c73046560d6"
TRILOGY_I_CHARACTER_INTENT = "7908ba9dea2d70d32c17b26ac991255bddf5d43fb8fb65f2aadc67e059cfa10c"
TRILOGY_I_EXPRESSION_INTENT = "d9b54a1f13005b90ded7be2dca12daaadf2c99bb31bbc769949f0525b976ca77"
TRILOGY_I_ENVELOPMENT_INTENT = "41f1e6a438497e8b83df03d28ad6fa27f16c71036b63655897ba0010f1bf2ba5"
TRILOGY_I_FULL_INTENT = "a53b7d283c2b4509e3d6ff9ef6cc0a20735d39e4664080134ee7ea17b6369a70"
TRILOGY_FULL_INTENTS = (TRILOGY_I_FULL_INTENT,)
# Complete newly authored demo selections; keep the historical full-I policy
# and its launcher resource admission unchanged.
TRILOGY_DEMO_FULL_INTENTS = {
    "d2baced4ce5344f72f0e533f783afe187a55638ee037b460e158295b2006bac0": ("I",20160000),
    "c78f2ecdcf84d7ade52bc44dd94e0dd4e7e5e31b74b9f6bd48295921272d408f": ("II",17510400),
    "1c3d3977255968c8c71d741b3c417245927fe6541c7f665396aaac0f29400d4c": ("III",19067586),
}
TRILOGY_IMMERSIVE_INTENTS = (TRILOGY_I_PREVIEW_INTENT,TRILOGY_I_PRESENCE_INTENT,TRILOGY_I_RICHNESS_INTENT,TRILOGY_I_CHARACTER_INTENT,TRILOGY_I_EXPRESSION_INTENT,TRILOGY_I_ENVELOPMENT_INTENT,*TRILOGY_FULL_INTENTS,*TRILOGY_DEMO_FULL_INTENTS)
IMMERSIVE_REVIEW_INTENTS = (*HONEY_IMMERSIVE_INTENTS,*TRILOGY_IMMERSIVE_INTENTS)
TRILOGY_FULL_TIMEOUT_SECONDS = 10800
HONEY_IMMERSIVE_CLOCK = (5008696, 7012174)
HONEY_IMMERSIVE_EVIDENCE_BYTES = 128*1024**2


def immersive_levels(intent_id):
    if intent_id in TRILOGY_IMMERSIVE_INTENTS:
        return {"raw_target_lufs":-20.,"dialnorm_dbfs":-20,"metadata_target_lufs":None}
    if intent_id == HONEY_IMMERSIVE_INTENT:
        return {"raw_target_lufs":-23.,"dialnorm_dbfs":-31,"metadata_target_lufs":None}
    if intent_id == HONEY_REAR_IMAGE_INTENT:
        return {"raw_target_lufs":-17.89,"dialnorm_dbfs":-18,"metadata_target_lufs":-30.94}
    if intent_id == HONEY_REAR_FULL_INTENT:
        return {"raw_target_lufs":-17.89,"dialnorm_dbfs":-18,"metadata_target_lufs":None}
    raise ValueError("Unknown frozen immersive review")


def immersive_clock(intent_id):
    if intent_id in TRILOGY_DEMO_FULL_INTENTS:
        return (0,TRILOGY_DEMO_FULL_INTENTS[intent_id][1])
    if intent_id == TRILOGY_I_FULL_INTENT:
        return (0,20160000)
    if intent_id in (TRILOGY_I_PREVIEW_INTENT,TRILOGY_I_PRESENCE_INTENT,TRILOGY_I_RICHNESS_INTENT,TRILOGY_I_CHARACTER_INTENT,TRILOGY_I_EXPRESSION_INTENT,TRILOGY_I_ENVELOPMENT_INTENT):
        return (1440000,5760000)
    if intent_id == HONEY_REAR_FULL_INTENT:
        return (0,13022609)
    if intent_id in HONEY_IMMERSIVE_INTENTS:
        return HONEY_IMMERSIVE_CLOCK
    raise ValueError("Unknown frozen immersive clock")


def surround_filename(intent_id, *, streamed):
    if intent_id in TRILOGY_DEMO_FULL_INTENTS:
        return "Copper-and-Air-"+TRILOGY_DEMO_FULL_INTENTS[intent_id][0]+"-beta1-surround.mp4"
    if intent_id == TRILOGY_I_ENVELOPMENT_INTENT:
        return "Copper-and-Air-I-bars17-64-envelopment-v6-surround.mp4"
    if intent_id == TRILOGY_I_EXPRESSION_INTENT:
        return "Copper-and-Air-I-bars17-64-expression-v5-surround.mp4"
    if intent_id == TRILOGY_I_CHARACTER_INTENT:
        return "Copper-and-Air-I-bars17-64-character-v4-surround.mp4"
    if intent_id == TRILOGY_I_RICHNESS_INTENT:
        return "Copper-and-Air-I-bars17-64-richness-v3-surround.mp4"
    if intent_id == TRILOGY_I_PRESENCE_INTENT:
        return "Copper-and-Air-I-bars17-64-presence-v2-surround.mp4"
    if intent_id == TRILOGY_I_FULL_INTENT:
        return "Copper-and-Air-I-full-surround.mp4"
    if intent_id == TRILOGY_I_PREVIEW_INTENT:
        return "Copper-and-Air-I-bars17-64-surround.mp4"
    if intent_id in HONEY_IMMERSIVE_INTENTS:
        return "Honey-in-the-Wiring-full-rear-open-surround.mp4" if streamed else "Honey-in-the-Wiring-refined-bars41-56-surround.mp4"
    raise ValueError("Unknown frozen immersive filename")


# Delivery naming is independent of the frozen audition and resource policies.
OFFICIAL_ATMOS_OUTPUTS = {
    **{key: (f"Copper-and-Air-{movement}-beta1-Atmos", frames)
       for key, (movement, frames) in TRILOGY_DEMO_FULL_INTENTS.items()},
    "271128c764ad514187dc3a169c83a9b34b20fbaf634842349bd7e17829aef14f":
        ("Cathedral-of-Light-Atmos", 8960000),
    "d1c3b96ed30ebf6a9728cb8f57330251f45c4dc535f9a3e906830510f9ac7741":
        ("Cathedral-of-Light-Confluence-Atmos", 10240000),
}


def official_atmos_stem(programme_id, expected):
    """One output per saved programme. Never interpolate user-supplied filenames."""
    import re

    intent, selection = expected["intent_id"], expected["selection"]
    if (not isinstance(programme_id, str) or not re.fullmatch("[0-9a-f]{64}", programme_id)
            or not isinstance(selection, list) or len(selection) != 2
            or any(type(x) is not int for x in selection)
            or selection[0] != 0 or selection[1] <= 0):
        raise ValueError("Official Atmos requires an original-zero saved programme.")
    if intent in OFFICIAL_ATMOS_OUTPUTS:
        stem, frames = OFFICIAL_ATMOS_OUTPUTS[intent]
        if selection[1] != frames:
            raise ValueError("Official demo encoding requires its complete original clock.")
        return stem
    if intent in IMMERSIVE_REVIEW_INTENTS and tuple(selection) != immersive_clock(intent):
        raise ValueError("Frozen review selection differs from its original clock.")
    return f"Balag-{programme_id}-Atmos"
