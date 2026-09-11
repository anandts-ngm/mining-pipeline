Both **3D MVI** and **3D IP inversion** do essentially the same mathematical job:

> **You measure something at the surface → divide the underground into thousands/millions of small 3D cells → let the computer change the property of each cell until the synthetic measurements resemble the real measurements.**

The physical property being solved for is different.

| Method                | Surface measurement                                   | 3D property estimated underground                                 |
| --------------------- | ----------------------------------------------------- | ----------------------------------------------------------------- |
| **3D MVI – MagArrow** | Magnetic field anomaly                                | **Magnetization vector** of each cell                             |
| **3D IP – ELREC Pro** | Voltage + voltage decay after current is switched off | **Chargeability**, usually together with resistivity/conductivity |

## 1. 3D MVI inversion — MagArrow

### What MagArrow actually measures

Your MagArrow is a **total-field scalar magnetometer**. It measures magnetic field strength in nanotesla (`nT`), along with GPS/IMU information. It is not directly measuring "ore" and it is not measuring the full X/Y/Z magnetic vector at each position. ([Geometrics][1])

Imagine flying over this:

```text
              DRONE + MAGARROW
                    ↓
       52,180 nT   52,250 nT   52,600 nT
  ───────────────────────────────────────── surface

                    ↑
               magnetic field

               ███████████
             ███████████████
             █ MAGNETIZED █
             █    ROCK     █
             ███████████████
```

The magnetic body changes Earth's normal magnetic field.

You see the disturbance from above.

### Step 1 — remove Earth's background field

Suppose MagArrow measures:

```text
Earth's normal field       ~52,000 nT
Measured field              52,450 nT

Magnetic anomaly = +450 nT
```

You normally also correct for things such as:

```text
raw MagArrow
      ↓
GPS synchronization
      ↓
remove bad/spiky readings
      ↓
drone/platform compensation
      ↓
base-station / diurnal correction
      ↓
level flight lines
      ↓
remove regional/IGRF field
      ↓
MAGNETIC ANOMALY
```

The inversion primarily works with this anomaly.

---

# Step 2 — cut the Earth into little cubes

The software creates something like:

```text
SURFACE
──────────────────────────────────

 □ □ □ □ □ □ □ □ □ □
 □ □ □ □ □ □ □ □ □ □
 □ □ □ □ □ □ □ □ □ □
 □ □ □ □ □ □ □ □ □ □
 □ □ □ □ □ □ □ □ □ □
 □ □ □ □ □ □ □ □ □ □
```

Think of each cube as perhaps:

```text
10 m × 10 m × 10 m
```

depending on your survey resolution and mesh design.

Each cube can contain some amount of magnetic material.

---

# Step 3 — MVI gives every cell a magnetic vector

This is the important part of **Magnetic Vector Inversion**.

A normal susceptibility inversion might say:

> "This cube has magnetic susceptibility = X."

MVI instead tries to determine a vector:

$$
\mathbf M = (M_x,M_y,M_z)
$$

So for every little cube, it estimates:

```text
       ↑ Mz
       │
       │     ↗ Magnetization
       │    /
       │   /
       └────────→ Mx
      /
     /
   My
```

Meaning:

> **How strongly is this rock magnetized, and in which direction?**

UBC-GIF describes MVI specifically as 3D magnetic inversion using **magnetic vector models**, distinct from conventional TMI/susceptibility inversion. ([UBC Geophysical Inversion Facility][2])

This matters because rocks can contain:

* induced magnetization from today's Earth's field
* remanent magnetization acquired in the geological past
* mixtures of both

So the magnetization direction does not necessarily line up perfectly with Earth's present field.

---

# Step 4 — the computer guesses a 3D model

Initially it might assume:

```text
Almost nothing magnetic underground.
```

Then it asks:

> "If the underground actually looked like this, what would MagArrow have measured?"

This is called **forward modelling**.

For example:

```text
MODEL #1

□ □ □ □ □
□ □ □ □ □
□ □ █ □ □
□ □ █ □ □
□ □ □ □ □

        ↓

Predicted magnetic anomaly:

100  180  240  170  100 nT
```

But your MagArrow really measured:

```text
110  260  600  280  120 nT
```

Bad fit.

So the inversion changes the underground cubes.

```text
MODEL #2

□ □ □ □ □
□ □ █ □ □
□ █ █ █ □
□ █ █ █ □
□ □ █ □ □

        ↓

Predicted:

108  250  580  275  118 nT
```

Much better.

The algorithm repeats this many times:

```text
Guess underground
       ↓
Forward model
       ↓
Predict MagArrow response
       ↓
Compare predicted vs observed
       ↓
Adjust 3D magnetization
       ↓
Forward model again
       ↓
...
```

until:

```text
Predicted data ≈ Real MagArrow data
```

within the expected measurement/error level.

UBC magnetic inversion explicitly uses an objective function, depth weighting and regularization to find models that both fit the data and remain geologically/mathematically reasonable. ([UBC Geophysical Inversion Facility][3])

---

# The final MVI result

Instead of this:

```text
            Magnetic anomaly map
              seen from above

             + + + + +
           + + + + + + +
             + + + + +
```

you obtain something like:

```text
               SURFACE
────────────────────────────────

       low magnetization
            ░░░░
         ░░░░░░░░
            ███
          ███████
         █████████
           █████
             █

          high magnetization
```

And every cell can contain:

```text
Mx
My
Mz
```

from which you can calculate **magnetization amplitude**:

$$
|\mathbf M|
=
\sqrt{M_x^2+M_y^2+M_z^2}
$$

and magnetization direction.

So instead of just:

> "There is a magnetic anomaly here."

you can interpret:

> "There may be a magnetized body starting around this depth, continuing down here, with this approximate geometry."

---

# Why that's useful for exploration

For your MagArrow survey, a magnetic anomaly might come from:

```text
magnetite
pyrrhotite
mafic/ultramafic rocks
intrusions
alteration
fault-related magnetization
iron-rich formations
etc.
```

MVI helps convert the **2D-looking airborne anomaly** into a plausible **3D magnetization distribution**.

But:

### MVI does NOT directly say "ore here."

For example:

```text
HIGH MAGNETIZATION
       ↓

Magnetite-rich ore?       possible
Magnetic host rock?       possible
Mafic intrusion?          possible
Pyrrhotite?               possible
Unrelated magnetic unit?  possible
```

You need geology + IP + geochemistry + drilling etc. to distinguish them.

---

# 2. 3D IP inversion — ELREC Pro

This works on a very different physical principle.

The ELREC Pro is a **time-domain IP/resistivity receiver**. It measures primary voltage and the voltage decay after the transmitted current is turned off. It can measure multiple chargeability windows; IRIS specifies up to 20 programmable IP windows. ([Iris Instruments][4])

Think of IP as asking:

> **Can the ground temporarily store electrical charge?**

---

# Step 1 — put electricity into the ground

You have transmitting electrodes:

```text
A                           B
│                           │
↓ current                   ↑
──────────────────────────────── ground

        current travels
       through the Earth
```

The transmitter sends current:

```text
ON
OFF
ON reversed
OFF
```

The ELREC Pro observes voltages using potential electrodes.

---

# Step 2 — measure the ground while current is ON

Suppose current is flowing:

```text
A +        M       N        B -
│          │       │        │
↓          ↓       ↓        ↑
───────────────────────────────
       electrical current
```

From current and voltage, you obtain **apparent resistivity**.

Very simplified:

$$
\rho_a
=
K\frac{V}{I}
$$

where:

* \(V\) = measured voltage
* \(I\) = injected current
* \(K\) = geometry factor determined by electrode positions.

This tells you how strongly the ground resists electrical current.

---

# Step 3 — switch the current OFF

This is where IP becomes interesting.

For normal material:

```text
Current OFF

Voltage
│\
│ \
│  \
│   \____
└──────────── time

decays quickly
```

But certain materials become electrically polarized.

When the current is removed:

```text
Voltage
│\
│ \
│  \
│   \
│    \
│     \______
└────────────── time

slower decay
```

The ELREC measures this decay.

The instrument reports **chargeability**, commonly expressed as something like:

```text
mV/V
```

IRIS documents that the ELREC Pro records the IP decay over multiple time windows, as well as apparent resistivity and associated quality/statistical information. ([Iris Instruments][4])

---

# Why sulfides can cause this

A useful simplified picture is:

```text
electrical current
→ → → → ● ← ← ← ←
          ↑
       sulfide
       grain
```

Charge accumulates around grain/fluid boundaries.

When you shut the current off:

```text
● → stored charge slowly disappears
```

So sulfide-bearing rocks can produce significant chargeability.

Especially:

```text
disseminated sulfides
```

can produce strong IP responses.

---

# Step 4 — collect many electrode combinations

One measurement isn't enough.

You move/change combinations of:

```text
A  B = current electrodes
M  N = voltage electrodes
```

For example:

```text
Measurement 1

A B M N
│ │ │ │
────────────────────────────

Measurement 2

  A B M N
  │ │ │ │
────────────────────────────

Measurement 3

A       M N       B
│       │ │       │
────────────────────────────
```

Each configuration sees a slightly different underground volume.

With enough measurements from multiple lines/electrodes, you get overlapping sensitivities through the ground.

---

# Step 5 — again, make a 3D mesh

Just like MVI:

```text
SURFACE
───────────────────────────

□ □ □ □ □ □ □
□ □ □ □ □ □ □
□ □ □ □ □ □ □
□ □ □ □ □ □ □
□ □ □ □ □ □ □
□ □ □ □ □ □ □
```

But instead of magnetization, the cells contain electrical properties.

Typically you solve for something like:

### Resistivity

```text
Ω·m
```

and:

### Chargeability

```text
V/V
or
mV/V
```

---

# Step 6 — invert resistivity first

The computer asks:

> "What distribution of resistive/conductive rock would produce the voltages we measured?"

For example:

```text
Initial Earth

□ □ □ □ □
□ □ □ □ □
□ □ □ □ □
□ □ □ □ □
```

Forward modelling predicts voltages.

Compare:

```text
Observed ELREC voltage
vs
Predicted voltage
```

Then adjust:

```text
□ □ □ □ □
□ ░ ░ ░ □
□ ░ █ ░ □
□ □ █ □ □
```

until the calculated responses fit.

This gives a **3D resistivity model**.

---

# Step 7 — invert the IP chargeability

Then the IP measurements are used to estimate:

```text
Where is the chargeable material?
```

For example:

```text
Chargeability

SURFACE
─────────────────────────
□ □ □ □ □ □
□ □ □ □ □ □
□ □ ░ ░ □ □
□ ░ █ █ ░ □
□ █ █ █ █ □
□ ░ █ █ ░ □
```

where:

```text
□ = low chargeability
░ = medium
█ = high
```

Conceptually the computer again performs:

```text
Guess chargeability
       ↓
Calculate expected IP response
       ↓
Compare with ELREC measurements
       ↓
Change cells
       ↓
Calculate again
       ↓
...
       ↓
Observed ≈ predicted
```

IRIS specifically notes that ELREC Pro data can be processed into 3D true resistivity/IP sections with 3D inversion software. ([Iris Instruments][4])

---

# What your final 3D IP model means

You may get something like:

```text
                ground
────────────────────────────────
        conductive zone
             ↓
          ░░░░░
        ░░████░░
       ░████████░
          ████
           ██
```

With separate volumes for:

### Resistivity

```text
High resistivity
      ↕
Low resistivity
```

and:

### Chargeability

```text
Low IP
      ↕
High IP
```

That combination is much more useful than IP alone.

---

# For mineral exploration

A classic target could be:

```text
HIGH CHARGEABILITY
        +
LOW / MODERATE RESISTIVITY
        +
MAGNETIC ANOMALY
        +
GEOLOGICAL STRUCTURE
        +
GEOCHEMICAL ANOMALY
```

Then confidence rises substantially.

For example:

```text
                 SURFACE
────────────────────────────────

MAG MVI
                       █████
                     █████████
                       ████
                         │
                         │
IP chargeability       █████
                      ███████
                       █████
                         │
                         ▼

                 POSSIBLE TARGET
```

---

# MVI vs IP in one example

Imagine there is a sulfide body underground containing **pyrrhotite + chalcopyrite**.

### MagArrow

Pyrrhotite may be magnetic.

So MagArrow sees:

```text
+500 nT magnetic anomaly
```

MVI tries to answer:

> **Where is the magnetized material producing that anomaly?**

Result:

```text
3D magnetized body
```

---

### ELREC Pro

The sulfide grains can polarize.

So IP sees:

```text
40 mV/V chargeability
```

IP inversion asks:

> **Where is the chargeable material producing that decay response?**

Result:

```text
3D chargeable body
```

---

# If they overlap

Now suppose:

```text
          MVI

        ███████
       █████████
         █████
           │
           │
           ▼

          IP

         █████
       █████████
        ███████
```

and both occupy roughly the same coordinates/depth.

That is much more interesting than either anomaly by itself.

You might have:

```text
               Magnetic
                  +
              Chargeable
                  +
            Conductive/resistive
                  +
               Geology
                  +
             Geochemistry

                  ↓

          PRIORITY DRILL TARGET
```

although still **not proof of ore**.

---

# The single most important concept

Neither inversion is an underground scanner.

You are not doing:

```text
measurement
    ↓
true underground image
```

You're doing:

```text
SURFACE MEASUREMENTS
        ↓
"What underground model could
 reasonably explain these?"
        ↓
MATHEMATICAL OPTIMIZATION
        ↓
PLAUSIBLE 3D EARTH MODEL
```

This distinction is critical because geophysical inversion is **non-unique**.

For example, these two magnetic bodies:

```text
Shallow + weak

     ██
     ██


Deep + strong


     █████
     █████
```

may produce very similar measurements at the surface.

The same problem exists in IP.

Therefore inversion uses things such as:

* regularization
* smoothness constraints
* depth weighting
* data uncertainties
* reference/background models
* topography
* mesh design

to select one reasonable solution from many possible solutions. UBC's magnetic inversion documentation specifically discusses depth weighting and model objective functions for this reason. ([UBC Geophysical Inversion Facility][3])

## For your actual datasets

Your workflow is roughly:

```text
                MAGARROW
                    │
        total magnetic field
                    ↓
        clean / compensate
                    ↓
      base-station correction
                    ↓
      regional/IGRF removal
                    ↓
          magnetic anomaly
                    ↓
               3D MVI
                    ↓
       ┌────────────┴───────────┐
       │                        │
magnetization amplitude   magnetization direction
       │
       ↓
3D magnetic target
```

versus:

```text
               ELREC PRO
                    │
        Vp + IP decay windows
                    │
        electrode geometry
                    │
             injected I
                    ↓
               QC data
                    ↓
           ┌────────┴────────┐
           │                 │
       DC inversion      IP inversion
           │                 │
           ↓                 ↓
   3D resistivity     3D chargeability
           │                 │
           └────────┬────────┘
                    ↓
             3D IP target
```

And then the useful exploration step is to put them into the **same coordinate system and 3D volume** and ask where **MVI + IP + geology + geochemistry + drillholes** coincide. That is where these two inversion methods become substantially more valuable together.

[1]: https://www.geometrics.com/product/magarrow/?utm_source=chatgpt.com "MagArrow II UAV-Enabled Magnetometer - Geometrics : Geometrics"
[2]: https://gif.eos.ubc.ca/software/licenses_academic?utm_source=chatgpt.com "Academic Licensing | UBC Geophysical Inversion Facility"
[3]: https://gif.eos.ubc.ca/sites/default/files/magnetics_inv.pdf?utm_source=chatgpt.com "3-D Inversion of Magnetic Data"
[4]: https://www.iris-instruments.com/Pdf_file/Elrec_pro.pdf?utm_source=chatgpt.com "ElrecPro_Gb"
