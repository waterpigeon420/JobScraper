Question: Tell us about work you're proud of. From a job, a side project, school, paid or unpaid. We care more about what you've done than where you did it. * 
Answer: The work I'm proudest of is an ICML workshop paper on grid-based approximate nearest neighbor search, which I've been on for the last year with Noah Flynn (ex-applied scientist at AWS AI Labs, current research scientist at Google Cloud AI lab and adjunct at UC Berkeley) and a team of silicon valley SWE, Berkeley and Waterloo affiliated collaborations.

The motivation is faster attention mechanisms. Standard attention is quadratic in sequence length, and there's an active field trying to approximate it using nearest-neighbor retrieval over keys. Most existing ANN methods such as HNSW, IVF are not ideal fits, because they were designed for offline indexing rather than the high-recall, low-latency, query-batched. Constantly re-indexed workload attention actually demands. We designed a grid-based system with GPU-accelerated fused kernels, BFS fallback for sparse cells, and a tunable multiprobe parameter, then benchmarked it across SIFT, GIST1M, and DEEP at up to 100M vectors.

The part I'm actually proud of is the theory. I derived recall bounds for multiprobe queries on grid partitions from first principles, then extended the analysis to k > 1 nearest neighbors, which required some non-trivial generalization. The bounds held up empirically. That work is what made the engineering meaningful, because without theory the recall-speed tradeoffs would just be a benchmark table; with it, the Pareto-optimal operating points have a reason to exist.

The natural extensions are what I'm most excited about going forward. The clearest next step is a learned embedding that targets the conditions my theoretical bound assumes. The bound currently rests on uniform data and uniform queries,while real data lives on a complex manifold. A CNN encoder trained with uniformity, rank-preservation, and grid-cell-locality objectives can manufacture those conditions and let the closed-form analysis hold in practice. That combination of theory and learned embeddings is uncommon in the ANN literature, since most papers do one or the other. Product quantization is the other natural integration, particularly for re-ranking distances within the candidate set.

The reason I am proud of this is that I came to it from an ECE background, not a research ML one, and I taught myself most of the underlying ideas (kernel methods, probability bounds, GPU memory hierarchies) to make real contributions. Having external collaborators choose to work on something this technical with me was the validation I cared most about.



Question: How do you actually use AI in your work, and where have you found it doesn't quite work? * 
Answer: Most of my AI workflow took shape during the SoilMate project, which started as undergrad research and turned into a full product attempt: a chemical-free soil analysis device combining NIR spectroscopy, hardware sensors, and ML for NPK prediction. I was the lead ML researcher, with a background in real-time signal processing and almost none in agriculture, soil chemistry, or chemometrics. The project required me to move across all of those domains in months. That was when AI stopped being a productivity boost layered on top of regular work and became how I actually worked.

I would form an intuition from signal processing or systems (the spectral input must have structure at some scale; these features should be redundant; the loss surface should behave like X), then use an LLM to test the intuition against the literature, to write boiler plate code and design an experiment to falsify or confirm it, and learn the mathematical tools needed to evaluate the result. SHAP, mutual information, PCA, attention over spectral channels, by working through the math with the model and then designing ablations to verify. I could operate in chemometrics, agronomy, and ML simultaneously without needing a separate mentor in each which achieved the 40% improvement over baseline that won Hatchery UofT.

I use the same workflow now on my ANN research. Theoretical derivations, recall bound extensions, GPU kernel design choices all go through extended conversations with the model where I treat it as a thinking partner rather than an answer source. The output is mine, but the depth of exploration is something I could not sustain alone at the same time.

It failed for research tasks that required long context. On extended research conversations that span a full pipeline (data ingestion, preprocessing, architecture, evaluation, ablations), the model starts mixing things up. Which experiment produced which number, which variable refers to which concept, which design decision was already locked in, which version of the architecture is the current one. I ended up doing the bookkeeping: holding the pipeline and the conceptual mapping in my head so I could catch the model when it confidently described a different version of the project than the one we were actually working on. That was the failure mode that bit me the most. The smaller version of it is confident specifics on individual claims: results that don't exist, papers that don't exist, library versions deprecated two releases ago. I now check any quantitative claim, citation, or API surface before relying on it, and I phrase questions as "if this paper said X, what would the implication be" rather than "did this paper say X," which sidesteps the issue while keeping the reasoning useful.

Question: Tell us a quick story about a time you learned something new and shipped real work with it. * 

Answer: My capstone was a clinical wearable system for predicting urinary events in patients with overactive bladder. I owned the pipeline end-to-end: accelerometer sensor on the patient, Bluetooth ingestion on Android, server-side data collection, model training, and model inference. The thing I had to learn from scratch was the Android-to-Java-to-MbientLab bridge.

MbientLab's IMU SDK is an old Java library that did not interact cleanly with the React Native frontend our team had committed to. The only way to expose its functionality was a Java Native Interface bridge: a Java module wrapping the SDK calls, exposed through React Native's native module system, with the threading and lifecycle handled correctly so we could stream sub-second accelerometer readings without dropping samples. I had no Android or JNI background going in. I learned what I needed by working through the React Native bridge documentation, the MbientLab SDK source code, and a lot of small experiments to figure out which threading and batching model would not deadlock the sensor at our predetermined collection frequency.

On the mobile app side, I built it with an offline centric architecture in mind, local buffering on the device, compression before transmission, and deferred synchronization when connectivity allowed. Patient mobile plans could not be hammered with continuous sub-second uploads, and sensor data could not be dropped when the network was bad.

Downstream, the data went to a long-lived EC2 poller batching to S3 (we deliberately avoided Lambda because sub-second invocations made per-call overhead dominant), then to a training pipeline for an LSTM + CNN + Dense NN ensemble that hit 96% accuracy on urinary event detection. The React frontend tied it together for the clinicians evaluating it.

The unfamiliar piece ended up being load-bearing. If I had defaulted to a stack I knew, the architecture (and the product) would have been worse.


For my ECE capstone, I built a clinical wearable end-to-end for predicting urinary events in overactive bladder patients. I worked on accelerometer data ingestion, Android app, server-side collection, and an LSTM+CNN ensemble that hit 96% accuracy. The piece I had to learn from scratch was a JNI bridge between React Native and MbientLab's Java IMU SDK as the IMU SDK was quite antiquated and did not work well with the stack we had already committed to. I worked through the React Native bridge docs and the SDK source until I had a threading and batching model that wouldn't deadlock the sensor at sub-second sampling. On the mobile side I built it offline-first with local buffering, compression, and deferred sync so patient data plans weren't overcharged and no samples were dropped on bad connectivity, then downstream piped to a long-lived EC2 poller batching to S3 (we avoided Lambda because per-invocation overhead dominated at sub-second rates). 

Question: Do you have experience managing CI/CD pipelines, environment configurations, and deployment validation across dev, test, and production environments? 
Answer: The most direct example is the JIT (Just-in-Time) environment system I built using Linux GitLab Runners. The core problem was that developers were catching integration bugs late because local setups diverged from production. I deployed on-demand environments that mirrored production parity — same container configs, same service dependencies — so testing happened in a realistic context before anything promoted forward. That significantly reduced the integration bug rate that was slowing down the SDLC.
On the deployment and configuration side, I worked with Kubernetes on AKS and Docker to orchestrate our data pipeline services. Part of that involved the zero-trust intra-service auth system I built using OpenID and Kubernetes Service Accounts — token rotation was fully automated, which meant no manual credential management across environments and no drift between dev and prod secrets handling.
For deployment validation, the observability stack I built on Prometheus and Grafana gave us real-time visibility into service health post-deploy — automated alerting meant we caught regressions quickly rather than waiting for incident reports.
So across the pipeline — environment provisioning, containerized deployments, config management, and post-deploy validation — I had hands-on ownership at PocketHealth.
Project name: Low-Cost Soil Nitrogen Estimation from LED-Simulated Vis–NIR Spectra
Problem Statement
Work by Yang et al. shows that high-resolution Vis–NIR spectra can reliably regress soil Nitrogen (N). Those results rely on lab-grade spectrometers (often $20k+), making field deployment impractical at scale.

Goal: Provided that we have access to NIR LEDs, we want to simulate a soil spectra collected by a spectrometer made out of these LEDs to test whether discrete IR/NIR LED wavelengths (from real, off-the-shelf components) can approximate the full spectrum well enough to predict N, enabling a future hardware device under a few thousand dollars built using LEDs instead of a full-lab grade spectrometer, making it field deployable as well.

This project was done in collaboration with Professor Michael Guerzhoy, MIE department at the University of Toronto St. George.

Data and Relevant Metrics
Data: Similar to the paper by Yang et al, we use the LUCAS soil spectroscopy dataset. It contains infrared reflectance scans of soil from all the EU nations with their associated, chemically verified, soil Nitrogen values in g/kg of soil along with other soil metrics such as soil electrical conductivity(EC) and pH. Our input data is the processed spectra, EC and pH values into a hybrid model. An example spectra data point is given in figure 1.

Relevant Metrics: The metrics we consider relevant to assess the efficacy of our model include:

• Relative Percentage Difference(RPD) between predicted and test set, it is calculated by dividing the standard deviation of our test set the root mean squared error between the test set and our predicted values. We aim for an RPD ≥ 3, the gold standard for soil ML models, but consider values above 2.5 acceptable as they still indicate reliable predictive performance in soil property estimation.

• Accuracy of the model for binned ranges of Nitrogen values (in g/kg of soil) in the dataset, the bins are ["0-2", "2-5", "5-10", "10-20", "20+"]

LED Measurement Simulation (Optical Model)
The goal of this project is to demonstrate that a discrete spectrometer built using IR and visible wavelength LEDs can capture feature-rich spectra suitable for reliable regression of soil nitrogen content. To evaluate this, we discretized the original LUCAS soil spectra, which has a 0.5 nm resolution spanning 400–2500 nm, down to 30 points corresponding to the wavelengths of our selected LMS LEDs (list provided in the Jupyter notebook).

Rather than simply sampling the LUCAS spectra at the chosen LED peak wavelengths, we adopted a more realistic approach to simulate the measurements that would be collected by actual hardware. According to the LMS LED datasheets, each diode exhibits a Gaussian-shaped intensity distribution centered at its peak emission wavelength, with additional parameters such as FWHM defining the spectral spread. We modeled this by convolving each Gaussian distribution with the original high-resolution LUCAS spectra and then scaling the results, thereby generating a discretized (or LED-degraded) spectrum that better approximates real sensor output. For simplicity at this stage, we did not introduce electronic or environmental noise. This allows us to first establish the efficacy of the discretization method in preserving predictive power before introducing additional hardware-related complexities.

Method (Modeling & Training)
Preprocessing

Loading: Data was loaded as a pandas dataframe

Train/Test/Val Split: Test and Validation datasets were split from the train dataset before augmentation, only the train dataset was augmented.

Data Augmentation: Certain spectra corresponding to higher values of soil Nitrogen, particularly values between 10-20 g/kg and greater than 20 g/kg were underrepresented in the data set. This resulted in poor generalization during previous model runs. Therefore, synthetic spectra and pertinent Nitrogen, EC and pH values were generated by using a linear combination of two random data points from each underrepresented bin; each sample was generated using different random points for diversity.

LED Degradation: All Spectra in the train, test and val sets were discretized using the method described in the LED Measurement Simulation section. We applied an absorbance transformation because absorbance has a more linear relationship with soil chemical concentrations and highlights subtle spectral features compared to raw reflectance. We also used Standard Normal Variate (SNV) to correct for scatter effects and baseline shifts, improving comparability across soil samples. An example of the fully preprocessed input spectra is given in figure 2.

Nitrogen data log transformation: Because the nitrogen data are heteroskedastic and span a wide range (0–38 g/kg of soil), a log transformation was applied. This reduces the dynamic range and stabilizes variance across the dataset, making the distribution more uniform. By compressing high values and spreading out lower values, the transformation mitigates heteroskedasticity and improves regression performance by allowing the model to focus on relative differences rather than being dominated by extreme values.

Model and Training:

Model rationale: LED spectra are short, ordered signals with local shape and long-range trends; the sequence path (BiGRU → Conv1D stack → GRU) learns both, while a separate tabular path encodes EC/pH context, and the fusion head models cross-interactions to predict N (g/kg).

Hyperparameters: GRU sizes (64 bi-directional, then 128) balance capacity and stability for tens of bands; Conv1D widths 64/128/192 with k=3 capture derivative-like motifs; GELU+BatchNorm and LayerNorm on recurrent blocks stabilize training; AdamW (lr = 2.5e-3, weight_decay = 1e-4), batch = 1024, 5-fold CV, and dropout 0.2 control overfitting while keeping the model compact.

Loss choice: Huber (δ = 0.352) behaves like L2 near the noise floor and L1 on outliers, fitting heteroskedastic, occasionally noisy soil assays better than pure MSE/MAE, typically lowering test RMSE—and thus improving RPD—without letting a few hard samples dominate training.

Training: Model was trained using 5-fold cross validation with early stopping and learning rate reduction on plateau. The best epoch from the best fold with the lowest loss value was used for testing. This is only executed after ensuring that the loss plots show no sign of aberrations, under or overfitting.

Results
0.8645
R²
Coefficient of determination

2.717
RPD
Relative Percentage Difference

Result Interpretability and Figures
Obtaining an RPD above 2.5 and an R² of 0.8645 demonstrates that, while fine-grained IR and NIR spectral detail is reduced through LED-based discretization, the model still preserves sufficient information to provide meaningful soil nitrogen estimates. Importantly, the highest classification accuracies are achieved in the 0–5 g/kg nitrogen range (84.05% for 0–2 g/kg and 71.78% for 2–5 g/kg), which also represents the majority of soils in the dataset. This is critical, as most agricultural soils naturally fall within this band.

For farmers, this means the device can reliably distinguish between nitrogen-deficient soils (0–2 g/kg) and moderately supplied soils (2–5 g/kg), providing actionable insights such as:

• Identifying nitrogen deficiency early → Farmers can detect when soils are in the 0–2 g/kg range, prompting timely interventions with fertilizer before yields are significantly impacted.

• Avoiding over-application → Soils in the 2–5 g/kg range can be recognized as already having moderate nitrogen levels, reducing unnecessary fertilizer use and cutting input costs.

• Targeted management → Because these ranges dominate most farmland conditions, farmers can trust that the device will not give misleading or erratic results in the most relevant operating zones.

Even though performance at higher nitrogen concentrations (10+ g/kg) is weaker, this is less concerning since such values are rare in real-world agricultural contexts. Thus, the model and LED spectrometer together provide a practical, low-cost tool for guiding day-to-day nitrogen management with confidence in the ranges that matter most.
