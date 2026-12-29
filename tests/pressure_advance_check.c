// Compares the running sums used for pressure advance smoothing with the plain
// walk over the moves (kin_extruder.c has both). Built and run by
// test_pressure_advance_sums.py. Not part of Klipper.
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include "kin_extruder.c"

void errorf(const char *fmt, ...) { (void)fmt; }

static uint32_t seed;
static double
rnd(double lo, double hi)
{
    seed = seed * 1664525u + 1013904223u;
    return lo + (hi - lo) * ((seed >> 8) / 16777216.);
}

// Append a random print: mostly very short moves, with travels (no
// extrusion), retractions, waits and slow purges between them
static double
add_moves(struct trapq *tq, double t, double *pos, int count, double usual_t)
{
    for (int i = 0; i < count; i++) {
        double k = rnd(0., 1.), move_t = usual_t * rnd(.2, 2.), v = rnd(0., 8.);
        double axes_r = 1., pa = 1.;
        if (k > .97) {
            move_t = rnd(.002, .2); axes_r = 0.;            // travel
        } else if (k > .96) {
            move_t = rnd(.01, .04); axes_r = -1.; pa = 0.;  // retract
            v = 40.;
        } else if (k > .955) {
            move_t = rnd(1., 8.); pa = 0.; v = 2.5;         // purge
        } else if (k > .95) {
            t += rnd(.001, .3);                             // wait
        }
        double at = move_t * rnd(0., .5), dt = move_t * rnd(0., .5);
        double start_v = v * rnd(0., 1.), accel = at ? (v - start_v) / at : 0.;
        trapq_append(tq, t, at, move_t - at - dt, dt, *pos, 0., 0.
                     , axes_r, pa, 0., start_v, at ? v : start_v, accel);
        t += move_t;
        double cv = at ? v : start_v;
        *pos += axes_r * ((start_v + .5 * accel * at) * at
                          + cv * (move_t - at - dt)
                          + (cv - .5 * accel * dt) * dt);
    }
    return t;
}

static double
now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec * .000000001;
}

int
main(int argc, char **argv)
{
    seed = atoi(argv[1]);
    double usual_t = atof(argv[2]), smooth_time = atof(argv[3]);
    int count = atoi(argv[4]), timing = argc > 5;
    struct stepper_kinematics *sk = extruder_stepper_alloc();
    struct extruder_stepper *es = container_of(sk, struct extruder_stepper, sk);
    struct trapq *tq = trapq_alloc();
    sk->tq = tq;
    double pos = 0., hst = .5 * smooth_time;
    double first = 1., t = first;
    extruder_set_pressure_advance(sk, 0., .04, smooth_time);
    t = add_moves(tq, t, &pos, count / 2, usual_t);
    extruder_set_pressure_advance(sk, t, .08, smooth_time);
    t = add_moves(tq, t, &pos, count - count / 2, usual_t);

    double worst = 0., time_walk = 0., time_sums = 0., sink = 0.;
    long calls = 0;
    struct move *m;
    list_for_each_entry(m, &tq->moves, node) {
        if (m->print_time < first + hst
            || m->print_time + m->move_t > t - hst - .000001)
            continue;
        // Increasing times, as the step generation asks for them, then the
        // two ends of the move
        enum { N = 24 };
        double at[N + 2], walk[N + 2], sums[N + 2];
        for (int i = 0; i < N; i++)
            at[i] = m->move_t * (i + rnd(0., 1.)) / N;
        at[N] = 0.;
        at[N + 1] = m->move_t;
        double t0 = timing ? now() : 0.;
        for (int i = 0; i < N + 2; i++)
            walk[i] = pa_range_walk(m, at[i], &es->pa_list, hst);
        double t1 = timing ? now() : 0.;
        for (int i = 0; i < N + 2; i++)
            sums[i] = pa_range_integrate(m, at[i], &es->pa_list, hst, &es->win
                                         , sk->last_flush_time, tq);
        double t2 = timing ? now() : 0.;
        sk->post_cb(sk);
        time_walk += t1 - t0;
        time_sums += t2 - t1;
        for (int i = 0; i < N + 2; i++) {
            double diff = fabs(walk[i] - sums[i]) * es->inv_half_smooth_time2;
            worst = diff > worst || diff != diff ? diff : worst;
            sink += walk[i] + sums[i];
        }
        calls += N + 2;
    }
    if (timing)
        printf("%.0f %.0f ns\n", time_walk / calls * 1e9
               , time_sums / calls * 1e9 + 0. * sink);
    else
        printf("%ld %.3e\n", calls, worst);
    extruder_stepper_free(sk);
    trapq_free(tq);
    return 0;
}
