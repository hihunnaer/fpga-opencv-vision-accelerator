# MAC-array utilization (8x8 = 64 MAC/cycle)

| program | layer | op | shape | useful MACs | cycles (RTL) | MAC utilization | lane use (Cin/8-padded) |
|---|---|---|---|---|---|---|---|
| Net-M | 0 | CONV | 28x28x9->8 | 56,448 | 1609 | 54.8% | 56% |
| Net-M | 1 | POOL | 28x28x8 | - | 792 | - | - |
| Net-M | 2 | CONV | 14x14x8->16 | 225,792 | 3606 | 97.8% | 100% |
| Net-M | 3 | POOL | 14x14x16 | - | 400 | - | - |
| Net-M | 4 | CONV | 7x7x16->32 | 225,792 | 3680 | 95.9% | 100% |
| Net-M | 5 | POOL | 7x7x32 | - | 152 | - | - |
| Net-M | 6 | FC | 1x1x288->10 | 2,880 | 640 | 7.0% | 100% |
| Net-M | all | | | 510,912 | 10879 | 73.4% | |
| Net-M | | | | | | 4,596 inferences/s @ 50 MHz | |
| Net-W | 0 | CONV | 28x28x9->8 | 56,448 | 1609 | 54.8% | 56% |
| Net-W | 1 | POOL | 28x28x8 | - | 792 | - | - |
| Net-W | 2 | CONV | 14x14x8->16 | 225,792 | 3606 | 97.8% | 100% |
| Net-W | 3 | POOL | 14x14x16 | - | 400 | - | - |
| Net-W | 4 | FC | 1x1x784->9 | 7,056 | 1632 | 6.8% | 100% |
| Net-W | all | | | 289,296 | 8039 | 56.2% | |
| Net-W | | | | | | 6,220 inferences/s @ 50 MHz | |
