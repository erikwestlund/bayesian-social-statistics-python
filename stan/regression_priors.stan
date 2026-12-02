// Normal linear regression with a prior chosen for each parameter:
// y ~ normal(X * b, sigma)
//
// X holds every term, the intercept included, so each coefficient's prior
// applies to it as written, as with brms's 0 + Intercept. functions/recovery.py
// fits it with stan_fitter().
//
// Prior families, one per coefficient and one for sigma, with up to three
// arguments each (unused arguments are ignored):
//   0  flat: improper uniform; for sigma, uniform on (0, infinity)
//   1  normal(mean, sd)
//   2  student_t(df, location, scale)
//   3  exponential(rate), for sigma only
// sigma has a lower bound of 0, so a normal or Student t prior on it is
// folded at 0: Half-normal or Half-t, as in brms.
data {
  int<lower=1> N;
  int<lower=1> K;
  matrix[N, K] X;
  vector[N] y;

  array[K] int<lower=0, upper=2> b_family;
  array[K] vector[3] b_args;
  int<lower=0, upper=3> sigma_family;
  vector[3] sigma_args;
}
parameters {
  vector[K] b;
  real<lower=0> sigma;
}
model {
  for (k in 1:K) {
    if (b_family[k] == 1) {
      b[k] ~ normal(b_args[k][1], b_args[k][2]);
    } else if (b_family[k] == 2) {
      b[k] ~ student_t(b_args[k][1], b_args[k][2], b_args[k][3]);
    }
  }
  if (sigma_family == 1) {
    sigma ~ normal(sigma_args[1], sigma_args[2]);
  } else if (sigma_family == 2) {
    sigma ~ student_t(sigma_args[1], sigma_args[2], sigma_args[3]);
  } else if (sigma_family == 3) {
    sigma ~ exponential(sigma_args[1]);
  }
  y ~ normal_id_glm(X, 0, b, sigma);
}
