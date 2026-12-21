# Dataset

Photos of produce taken by the scale's own camera (OV5640 on an ESP32-S3), from above, in the bowl. 640 × 480 JPEG.

| `train/` | Photos |
|---|---|
| apple | 33 |
| banana | 118 |
| cucumber | 187 |
| orange | 108 |
| tomato | 89 |
| other | 216 |
| **Total** | **751** |

**other** is everything that must not be sold as fruit: an empty bowl, phones, computer mice, a remote, calculators, pens, cables, bags.

- `held_out.txt` lists the 138 photos of `train/` that were never used for training. `model/train.py` and `model/compare_models.py` respect it.
- `fresh/` has 37 photos taken after the model was finished. `labels.csv` gives the true label, the weight, and what the chip answered.

## Collected and checked

The photos were taken while using the scale: one or several pieces, moved and turned between shots, on two different tables, in daylight and lamp light. Every photo was looked at on contact sheets, and wrongly sorted ones were moved.

The installed model was trained on 894 photos. **Every photo in which a hand, arm or other part of a person can be seen was removed before publishing, and so were labels with personal data.** That is why there are fewer here, mostly in "other". In four of the fresh photos the outer edge, which the model does not see, was blacked out for the same reason. The files carry no EXIF data.

## Know before using it

One camera, one bowl and few sessions: a model trained only on this will not work on a different scale without photos from that scale. There are few apples. Neighbouring photos look alike, so do not split them at random: hold out whole blocks.

Licensed under [MIT](../LICENSE), like the rest of the repository.
