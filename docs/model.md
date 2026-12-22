# The model

## What it does

A photo goes in, six numbers come out: banana, apple, orange, tomato, cucumber, other. **Other** is what makes it usable in a shop. Without it, a phone on the scale would have to be some kind of fruit.

```mermaid
flowchart LR
    A[320 × 240 photo] --> B[Middle square, turned 180°] --> C[128 × 128 pixels] --> D[MobileNetV2 0.35, INT8] --> E[6 scores] --> F{70% sure, and 10 points ahead?}
    F -->|yes| G[Name and price]
    F -->|no| H[Try again, then Not sure]
```

**MobileNetV2** is built for small devices. A normal convolution looks at all colours and all neighbours together. MobileNetV2 splits this into two cheap steps, one filter per channel and then a mix of the channels, which takes a fraction of the work. Width 0.35 keeps about a third of the channels.

**INT8** stores every weight in one byte instead of four. The file shrinks to 649 KB, and the ESP32-S3 has instructions that multiply several bytes at once. Nothing was lost: the figures below are measured on the INT8 model, not the original.

**The decision** is a separate rule. One answer of 85% or more is accepted at once. Otherwise two equal answers in a row are needed, each at least 70% sure and 10 points ahead of the second guess. A wrong price costs more than a second try.

The online demo runs the same weights in JavaScript, with the same integer arithmetic. Drop in your own photo and you get what the chip would say.

## How it got here

| Version | Trained on | Accuracy | Not fruit, but sold as fruit |
|---|---|---|---|
| Public 36-class model | Studio photos | All 11 test bananas were "pineapple" | |
| 1 | 190 of our photos | 73.7% | 48.2% |
| 2 | About 650, cleaned | 87.4% | 0% |
| 3 | 737, some from real use | 91.0% | 0% |
| 4 | The same, turned to any angle | 98.8% | 0% |
| **5, installed** | 894, more help for weak items | **100%** | **0%** |

All on the same 167 held-out photos, INT8. The jump from 3 to 4 is a lesson about data: cucumbers lying the other way were unknown until the training photos were rotated.

Training starts from ImageNet weights. First only the new last layer learns, then the last 45 layers with a ten times smaller step. Each photo is also shown turned, dimmed, brightened, blurred, mirrored and shifted. Label smoothing keeps it from claiming 100% for everything, so a low score really means doubt.

## What the numbers are worth

| Installed model, 167 held-out photos | |
|---|---|
| Correct | 100% in the course report, 166 of 167 measured again for this release |
| Accepted at the first look | 95.2% |
| Half the light / a third / one and a half times | 98.2% / 95.8% / 100% |
| Turned by 90° | 100% |

- Held-out photos come from **the same sessions** as the training photos: same bowl, same room. Blocks of four consecutive photos were held out together so that near-identical frames could not sit on both sides, but it is still an easy exam.
- Only **4** of them are apples. That says almost nothing about apples.
- On **50 photos taken afterwards**, all 25 loose fruit photos and all 21 photos of other things were right. All 4 photos of tomatoes in a closed plastic tray were refused.

You can repeat the measurement on the published photos. `dataset/held_out.txt` lists those the installed model never saw (138 are published, the other 29 were left out for privacy):

```bash
python model/compare_models.py installed=firmware/camera/main/model.tflite
```

It gives 137 of 138, and nothing sold wrongly. The one miss is a cucumber that got "other" with 40%, so the scale would have asked instead of selling. The course report measured the same model file at 167 of 167. This photo sits on the edge, and which side it lands on can change with the software that shrinks the photo.

## Time

| Step on the camera board | At first | Now |
|---|---|---|
| Start the sensor (only when cold) | 723 ms | 721 ms |
| Find the exposure (only when cold) | 780 ms | 509 ms |
| Take the picture | 90 ms | 90 ms, 0 when warm |
| Decode the JPEG | 437 ms | 65 ms |
| Crop and shrink | 54 ms | 29 ms |
| **Model** | 460 ms | **292 ms** |
| **Total, cold / warm** | 2,560 / 970 ms | **1,720 / 400 ms** |

The model was only 18% of the first version's time. Taking a smaller picture gave more than a faster network could, and a 96 × 96 network that was faster made 20 wrong sales in 55 photos, so it was dropped. The scale hides the cold start by waking the camera as soon as the weight moves.

## Teach it a new fruit

The camera can learn anything you sell. You take 40 photos on your own scale, a training run turns them into a new model, and one button sends it to the scale. No programming, and no firmware to build. The app leads you through it in **Developer > Model**.

![The app says what to photograph](images/app-teach.webp)

### 1. Choose the item

Pick one of your products, or add a new one first.

### 2. Take the photos

A model only recognises what it has seen. If every photo shows a mango in the middle on a sunny morning, a mango at the edge in the evening is a stranger. That is why the app asks for five photos in each of eight situations:

| Situation | What you do | Why |
|---|---|---|
| **On its own** | One piece in the middle. Take it off and put it down again after every photo | The normal case |
| **Turned** | The other side, stem up, stem down | An apple looks different from below. Our cucumbers were unknown when they lay the other way |
| **Near the edge** | Left, right, front, back | Customers do not aim |
| **Two or three together** | A few pieces, arranged differently every time | People rarely buy one |
| **In a bag** | The thin bag your customers use: smooth, crumpled, tied | It shines and hides the colour |
| **In low light** | Switch a lamp off or shade the platform with cardboard | Evening |
| **In bright light** | Every lamp on, or sunlight | Noon at the window |
| **Other pieces** | Small, big, riper, greener: each photo a different one | No two fruits are alike |

The app looks at every photo at once and says when one is too dark, too bright or blurred, so you can take it again.

Then do the same for **Not fruit**, with four short situations: the empty platform, an empty bag, things that are not for sale, and goods you prefer to choose by hand. This is what keeps the scale from selling an empty bag.

Use the scale itself. Photos from a phone or the internet helped us very little, because they do not look like the pictures this camera takes.

### 3. Train

Press **Download my photos**, then choose one:

- **In the browser, for free.** [Open the training page](https://colab.research.google.com/github/Abdullatif-kh/massvision/blob/main/model/train.ipynb), choose *Runtime > Run all* and give it the ZIP. It runs on Google's computers, takes about 20 minutes and needs a Google account.
- **On your own computer.** Your photos do not leave it:

```bash
pip install tensorflow pillow numpy
python model/train.py --photos massvision-photos.zip
```

Our 751 photos are added by themselves, so the model keeps what it already knows. Every fifth photo of yours is held back from the training and used as an exam. At the end you read how many of them were right. If an item does badly, take more photos in the situations where it failed.

### 4. Load it

The result is one file, `massvision.mvmodel`: the network, the names and a checksum. Choose it in step 4 of the same page and press **Send it to the scale**. The camera board downloads it over Wi-Fi, checks every byte and starts it. **Back to the original** undoes it at any time.

### Train the original again

```bash
python model/train.py              # writes model/out/, touches nothing else
python model/train.py --install    # puts the new model into the firmware itself
```

The published set is smaller than the 894 photos the installed model saw, so a new training run will not give exactly the same model.
