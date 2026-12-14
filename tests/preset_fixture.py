"""Change one saved preset without resetting any other fixture fields."""


def update_preset(db, key, **changes):
    fields = db.get_preset(key)
    del fields["id"], fields["created_at"]
    db.save_preset(key, **{**fields, **changes})
