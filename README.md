# Layer 1.5: The Accounting Shield 🛡️
## Core Capabilities

* **Ingestion-Time Audit:** Calculates the Piotroski F-Score entirely in-memory. Assets missing YoY denominators (preventing division-by-zero faults) are quarantined.
* **The Ruin Sentinel:** Calculates a hybrid Altman Z-Score (Public Co. Formula) and FCF-burn metric at the gate. Fundamentally distressed assets are pruned before consuming expensive ML compute cycles.
* **Decimal Doctrine:** All monetary variables are cast directly from strings to `decimal.Decimal` to prevent IEEE 754 floating-point contamination downstream.

## The Philosophy
This component adheres to the doctrine of **Subtraction Engineering**. We do not fix bad data downstream; we kill it at the gate. Code is a liability.
