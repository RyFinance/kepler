// Coarse power only. Algorithm and edge conventions adapted from Astropy 8.0.3
// timeseries/periodograms/bls/bls.c. See ASTROPY-LICENSE.rst.
use std::slice;
#[derive(Clone,Copy,Default)]
struct Bin { y:f64,w:f64 }

fn scan<const SNR:bool>(times:&[f64], data:&[Bin], periods:&[f64], widths:&[usize], step:f64, pad:usize, out:&mut[f64])->bool{
    let mut total=Bin::default();
    for b in data { total.y=b.y.mul_add(b.w,total.y);total.w+=b.w; }
    let mut buf=Vec::new();
    let mut indices=vec![0u32;times.len()];
    for (&p,score) in periods.iter().zip(out) {
        let n=(p/step).ceil() as usize;
        if n>100_000 || n<=pad {return false;}
        buf.clear();
        buf.resize(n+pad+1,Bin::default());
        for (&t,i) in times.iter().zip(&mut indices){
            let phase=(-p).mul_add((t/p).floor(),t);
            *i=(phase/step) as u32;
        }
        for (&idx,b) in indices.iter().zip(data){
            let i=idx as usize+1;
            let Some(cell)=buf.get_mut(i) else{return false};
            cell.y=b.y.mul_add(b.w,cell.y);cell.w+=b.w;
        }
        buf.copy_within(1..1+pad,n);
        let mut acc=Bin::default();
        for b in &mut buf {acc.y+=b.y;acc.w+=b.w;*b=acc;}
        let mut best=f64::NEG_INFINITY;
        for &width in widths {
            if width>=buf.len(){return false;}
            for (a,b) in buf.iter().zip(&buf[width..]){
                let wi=b.w-a.w;
                let wo=total.w-wi;
                if wi<f64::EPSILON || wo<f64::EPSILON {continue;}
                let yi=b.y-a.y;
                let depth=(total.y-yi)/wo-yi/wi;
                let value=if SNR {depth/(1./wi+1./wo).sqrt()} else {0.5*wi*depth*depth};
                if depth>=0. && value>best {best=value;}
            }
        }
        if !best.is_finite(){return false;}
        *score=best;
    }
    true
}

/// # Safety
/// Caller supplies disjoint contiguous f64 arrays of the declared lengths.
/// The output is writable, and all allocations live through this call.
#[no_mangle]
pub unsafe extern "C" fn kepler_power_v1(t:*const f64,y:*const f64,w:*const f64,n:usize,p:*const f64,m:usize,d:*const f64,k:usize,pad:usize,snr:bool,out:*mut f64)->bool{
    if n==0 || m==0 || k==0 || pad==0 || pad>100 || n>2_000_000 || m>200_000 || k>128 {return false;}
    let times=slice::from_raw_parts(t,n);
    let weights=slice::from_raw_parts(w,n);
    let flux=slice::from_raw_parts(y,n);
    let periods=slice::from_raw_parts(p,m);
    let durations=slice::from_raw_parts(d,k);
    let step=durations.iter().copied().fold(f64::INFINITY,f64::min)/pad as f64;
    let widths:Vec<_>=durations.iter().map(|d|(d/step).round() as usize).collect();
    let data:Vec<_>=flux.iter().zip(weights).map(|(&v,&w)| Bin{y:v,w}).collect();
    let output=slice::from_raw_parts_mut(out,m);
    if snr {scan::<true>(times,&data,periods,&widths,step,pad,output)}
    else {scan::<false>(times,&data,periods,&widths,step,pad,output)}
}
