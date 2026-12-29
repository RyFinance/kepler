// Compute all control-phase depths. The caller supplies sorted finite times,
// normalized finite flux, matching buffer lengths and disjoint output storage.
#[no_mangle]
pub unsafe extern "C" fn kepler_controls_v1(
    times: *const f64, flux: *const f64, n: usize,
    centers: *const f64, count: usize, p: f64, d: f64, output: *mut f64,
) -> bool {
    if n == 0 || !(p > 0.0 && d > 0.0 && d < p / 4.0) { return false; }
    let t = std::slice::from_raw_parts(times, n);
    let y = std::slice::from_raw_parts(flux, n);
    let c = std::slice::from_raw_parts(centers, count);
    let out = std::slice::from_raw_parts_mut(output, count);
    let mut values = Vec::new();
    for (center, depth) in c.iter().copied().zip(out) {
        let eps = 64.0 * f64::EPSILON *
            center.abs().max(t[0].abs()).max(t[n-1].abs()).max(p).max(1.0);
        if eps >= p / 8.0 || !center.is_finite() { return false; }
        let start = ((t[0] - center) / p).floor();
        let end = ((t[n-1] - center) / p).ceil();
        if end - start > 1024.0 { return false; }
        values.clear();
        let r = d / 2.0 + eps;
        for k in start as i64..=end as i64 {
            let mid = center + k as f64 * p;
            let lo = t.partition_point(|&v| v < mid - r);
            let hi = t.partition_point(|&v| v <= mid + r);
            for i in lo..hi {
                let mut phase = (t[i] - center + p / 2.0) % p;
                if phase < 0.0 { phase += p; }
                if (phase - p / 2.0).abs() < d / 2.0 {
                    values.push(1.0 - y[i]);
                }
            }
        }
        if values.len() < 12 {
            *depth = f64::NAN;
        } else {
            let m = values.len() / 2;
            let odd = values.len() % 2 == 1;
            let (lower, v, _) = values.select_nth_unstable_by(m, f64::total_cmp);
            *depth = if odd { *v } else {
                (*v + lower.iter().copied().fold(f64::NEG_INFINITY, f64::max)) / 2.0
            };
        }
    }
    true
}

fn median(values: &mut [f64]) -> f64 {
    let m = values.len()/2;
    let even = values.len()%2 == 0;
    let (low, mid, _) = values.select_nth_unstable_by(m, f64::total_cmp);
    if even { (*mid + low.iter().copied().fold(f64::NEG_INFINITY, f64::max))/2.0 } else { *mid }
}

/// # Safety
/// The caller supplies three valid arrays of n doubles. Cycles are in time order.
/// A negative return requests the reference calculation.
#[no_mangle]
pub unsafe extern "C" fn kepler_support_v1(
    cycles: *const f64, offsets: *const f64, flux: *const f64, n: usize,
    duration: f64, threshold: f64, sparse: bool,
) -> i64 {
    let k=std::slice::from_raw_parts(cycles,n);
    let dt=std::slice::from_raw_parts(offsets,n);
    let f=std::slice::from_raw_parts(flux,n);
    let mut start=0;
    let mut count=0;
    let mut inside=Vec::new();
    let mut outside=Vec::new();
    while start<n {
        if !k[start].is_finite() || (start>0 && k[start]<k[start-1]) { return -1; }
        let cycle=k[start];
        inside.clear();
        outside.clear();
        while start<n && cycle==k[start] {
            let x=dt[start];
            if !f[start].is_finite() {return -1;}
            if x<duration/2.0 {inside.push(f[start]);}
            if x>duration && x<2.0*duration {outside.push(f[start]);}
            start+=1;
        }
        let (ni,no)=if sparse {(2,3)} else {(3,6)};
        if inside.len()>=ni && outside.len()>=no &&
           median(&mut outside)-median(&mut inside)>threshold {count+=1;}
    }
    count
}
