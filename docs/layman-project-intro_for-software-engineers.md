# Miix 700 cameras on Linux, explained for a web developer

This document explains the camera bring-up project on your Lenovo Miix 700 in terms of what you already know: TypeScript, Python, OOP, and ops work. The vocabulary comes first, then the story in five parts.

## Before Part 1: the vocabulary

You can read hardware documentation much like API documentation once you know the nouns. They build on each other, so read them in order.

- **Chip (IC, integrated circuit).** The chip itself is a fingernail-sized square of silicon called the **die**. A note on the material, since it is easy to get this backwards: silicon is not an inert carrier. It is a **semiconductor**, a material whose electrical conductivity can be precisely controlled during manufacturing, and that is the entire point of using it: billions of transistors are fabricated directly into the silicon's surface. The die is far too small and fragile to handle on its own, so it is glued onto a small carrier, the **package**, usually plastic or ceramic, and hair-thin wire bonds inside the package connect the die's edge to the package's metal legs. The black rectangle you picture when you hear "chip" is this assembly: silicon die, plastic or ceramic package, metal legs. Every chip has a **datasheet**: the manufacturer's reference for what the chip does, what each of its pins expects, and how to talk to it. Treat the datasheet as the chip's API reference, because that is exactly the role it plays.
- **Circuit board (PCB) and traces.** Chips are soldered onto a stiff board, the **printed circuit board**: the copper wiring pattern is applied photographically, like a photographic print, and then etched, so the wires are "printed on" rather than laid down individually. The board itself is a fiberglass-like plate with flat copper lines, called **traces**, fused onto its surface. Traces are simply wires in flat form: they are what connect the chips to one another. Two things you will meet below are really just groups of these traces: a power **rail** is a set of traces held at one voltage, and the I2C **bus** is a shared pair of signal traces.
- **Voltage and ground.** Electronics run on fixed DC supply voltages, commonly 1.8 V or 2.8 V in a tablet like this one. A component only works when its power pins receive the voltage the datasheet specifies. Too little and it doesn't switch on; too much and it is damaged. "Ground" is the shared 0 V return path everything measures against.
- **Power versus signals.** Everything a wire in this system carries falls into one of two categories. **Power** is a steady supply of energy at a fixed voltage: the component on the receiving end draws whatever current it needs from the line. A **data signal** is a voltage that encodes information: its level or its timing changes over time, and another chip reads those changes as values. The distinction is between feeding a component and talking to it. This matters for everything below: power pins get connected to rails, signal pins get connected to buses or to other chips, and in a datasheet every pin is documented as one or the other.
- **Pin.** One metal leg of a chip. Pins are the interface between the silicon inside and the traces on the circuit board: each one is a physical wire endpoint with a defined role stated in the datasheet. Some pins accept power, some carry data signals, some are bidirectional, and some are programmable.
- **Voltage rail (or just "rail").** A power line on the board that a regulator holds at one fixed voltage and that software can switch on and off. When someone says "the 1.8 V rail," they mean the specific line that sits at 1.8 V. Chips that need power are called **power consumers**, and each consumer is described by which rail feeds it. A rail is the hardware analogue of a named, switchable power supply channel.
- **Regulator.** The circuit that produces a rail: it takes some input (the battery, or a higher voltage) and holds one clean output voltage, with an enable switch the OS controls. When a driver "enables a regulator," it is switching that rail on.
- **PMIC (power management IC).** A single chip that packages many regulators plus a few programmable pins into one block. Phones and tablets put their cameras behind a PMIC because the camera needs several precise, independently switchable voltages from a compact chip. The one in this project is a TPS68470.
- **Sensor power domains: DOVDD, AVDD, DVDD.** A camera sensor needs three separate supplies: **DOVDD** feeds the I/O pins, **AVDD** the analog circuitry (the part that actually converts light to charge), **DVDD** the digital core. They are kept separate because the analog side is sensitive to electrical noise from the digital side. You will see all three in Part 1.
- **I2C bus.** A two-wire control bus shared by many chips on a board. Every chip on the bus has a 7-bit address; the processor can send bytes to, or request bytes from, that address. It is slow (designed for configuration, not data), and you will see it referred to as "the I2C bus," "the bus," or an address like `0x0c`.
- **Hardware register.** A small addressable slot, usually one byte, inside a chip. These are not CPU registers: they are configuration slots. Writing a byte to a register sets a value in the chip (a mode, a power level, a position); reading one returns a status. The datasheet's register map is the write/read contract for the chip, so "write register 0x04" is a hardware call of the chip's API.
- **GPIO (general-purpose I/O).** A single pin software can set (voltage present, called "high") or clear (0 V, "low"), or read as input. Used for simple on/off signaling between chips: a reset line, a "you may draw power now" line, an interrupt line.
- **Kernel driver.** A module that plugs into the kernel and operates one kind of hardware. It registers itself with a kernel subsystem, is invoked when matching hardware is discovered, and exposes the hardware's function to the rest of the system. It is the kernel's equivalent of an adapter class: a known interface the subsystem calls into, with a concrete implementation per device family.
- **Binding and probing.** "Probing" is when the kernel finds hardware and a driver initializes it; "binding" is the driver attaching to that device. Some pipelines initialize **asynchronously**: the kernel collects all components of a pipeline and only wires them together once every one of them has a driver bound. If any component never binds, the pipeline never completes. This is the behavior at the center of Part 2.
- **Actuator (VCM: voice coil motor).** The autofocus motor. A coil of wire around a magnet: driving current through the coil moves the lens holder along its axis, changing focus. Its position is set by writing registers on a small controller chip, over I2C.
- **ACPI.** Tables provided by the machine's firmware that describe to the OS what devices exist and how they are connected: identifiers, wiring, GPIO assignments. It is the machine's declarative inventory, written by the OEM, and it is what Linux reads instead of a Windows driver when one is absent.
- **ABI (application binary interface).** The compiled-level contract between the kernel and its loadable modules: struct layouts, function signatures, exported symbols. Kernel updates change these layouts, so an out-of-tree module compiled against one kernel version will not load on another. This is why Part 5 exists.

## Part 1: the power configuration

The cameras are powered through the TPS68470 PMIC, which outputs several rails at fixed voltages (1.8 V, 2.8 V, 1.2 V).

Linux already had a generic driver for that PMIC. But a generic driver is only half the implementation: it needs per-device data stating which of its output rails feeds which power input on this specific laptop's cameras. Two pieces of vocabulary from above, in context:

- **Output rail:** one of the PMIC's regulated, switchable supply lines. "VSIO 1.8 V" is one rail; "ANA 2.8 V" is another. Each has a name in the driver.
- **Input pin (power consumer):** a power input on the camera sensor or actuator, for example its DOVDD pin. The configuration file maps each consumer to a rail: this rail feeds that pin.

That mapping is supposed to come from the OEM's Windows driver, in a form Linux can consume. It didn't exist, so we produced it by measuring the actual voltages on your specific unit with a multimeter and writing the mapping file by hand. This was a data-only change: no driver code, just the per-device configuration the generic driver expected, which is the same division as a library class versus the config object you pass it.

Two of the PMIC's GPIO pins turned out to be undocumented and dangerous: driving them disables the camera subsystem entirely. That is the hardware equivalent of an undocumented endpoint that must not be called, and we found it by cross-reading the ACPI tables before touching anything.

## Part 2: the missing autofocus driver

The rear camera module contains an AD5823 actuator controller: a small chip, on the I2C bus at address `0x0c`, that drives the voice coil which moves the lens. The kernel had detected the chip and registered it as a dependency of the rear camera.

Remember the asynchronous binding model from the vocabulary: the camera pipeline controller waits until every component has a driver bound, and only then wires up the pipeline and exposes the camera to applications. The AD5823 had no driver in the kernel at all. The dependency never resolved, pipeline initialization never completed, and no cameras appeared, even though both sensors were detected and healthy. Nothing in the logs identified the missing driver as the cause; the system just waits, silently, forever.

So we implemented the driver. In concrete terms:

- It registers as an I2C client driver, so the kernel hands it the device when it finds address `0x0c` on the bus.
- It writes the chip's registers over I2C to control the lens: its datasheet map defines a RESET register, a MODE register, and a pair of registers holding a 10-bit focus position split across two bytes.
- It exposes one control to userspace: "focus position, 0 to 1023," through the kernel's standard video control interface.

Roughly a hundred lines of C. The moment the driver existed and bound, the dependency chain completed and both cameras appeared in every application.

## Part 3: image quality

Once the cameras streamed, two defects were visible:

**Constant refocusing.** libcamera, the middleware between applications and the kernel, implements autofocus as a feedback loop: measure image sharpness, move the lens, measure again. Every tuning parameter of that loop (how large a change triggers a full rescan, how many frames to ignore after a reset, when to declare focus stable) was a hard-coded constant in the C++ source. There was no configuration surface, so the behavior could not be adjusted without recompiling.

**Yellow tint.** Same pattern in the auto white balance algorithm: a fixed color-correction assumption, no per-camera calibration.

The fix was a refactor followed by tuning. We modified libcamera so both algorithms read their parameters from per-sensor YAML files, then wrote the values for your two sensors: hard-coded constants moved into configuration you can edit without a rebuild, the same move as extracting magic numbers into settings. We also added a "focus once, then hold" mode, because the continuous rescan was exactly what produced the visible pulsing.

## Part 4: a pre-existing race condition

Distro-provided libcamera components are signed and load directly into the process that uses them. Our rebuilt component is unsigned, so libcamera loads it as an isolated subprocess and communicates over IPC.

That isolated path has an unhandled reentrancy bug in stock libcamera: during shutdown, a synchronous IPC call runs a nested event loop, and that loop dispatches a stale async callback into objects already being destroyed. It is a use-after-free, structurally the same class of bug as an event handler firing after its target was disposed, and it crashed whatever application was streaming.

We patched the module-loading logic so an unsigned module with no signature data loads in-process, exactly like the signed ones, which avoids the IPC path entirely. The bug remains unfixed upstream; we chose the documented workaround rather than shipping a fragile fix to someone else's IPC layer.

## Part 5: surviving updates

Kernel updates change the ABI that out-of-tree modules compile against, so after every kernel update the drivers must be rebuilt or they silently stop loading. This is the one place the kernel differs sharply from what you know from the web world: there is deliberately no stable out-of-tree ABI, so recompilation on every kernel version is a fact of life, not an accident.

We set up DKMS, a hook system that registers your out-of-tree modules with the package manager: when a new kernel is installed, it automatically recompiles the drivers against it. Functionally it is a CI job that rebuilds your package whenever the platform version changes, so nothing depends on anyone remembering to do it manually.

## Summary

- **Configuration:** wrote the missing per-device power mapping (rail-to-pin) for an existing generic driver.
- **Code:** implemented a driver that did not exist (the AD5823 actuator), which unblocked an asynchronous dependency chain.
- **Refactor:** turned hard-coded algorithm constants into per-device YAML config, then tuned them.
- **Bugfix:** worked around an upstream reentrancy bug triggered only in our module-loading mode.
- **Ops:** automated rebuilds on kernel updates via DKMS.

The end state: both cameras work on that machine on a stock Fedora install, cold boot, no manual steps, and the drivers and documentation are published on GitHub for anyone with the same hardware.
