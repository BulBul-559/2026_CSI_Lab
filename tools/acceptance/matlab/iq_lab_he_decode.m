function iq_lab_he_decode(directory)
% Offline CSI Lab bench receiver for HE20 SU MCS0 IQB1 markers only.
% Prepare and verify with tools.acceptance.iq_he. The exchange is private.
% Do not select candidates by their proximity to a planned transmission.
request=jsondecode(fileread(fullfile(directory,'request.json')));
target=fullfile(directory,'response.json');
assert(request.schema_version==1 && numel(request.receivers)==2);
assert(~isfile(target),'Response already exists');
out=struct;
out.schema_version=1;
out.run_id=request.run_id;
out.round_no=request.round_no;
out.plan_hash=request.plan_hash;
out.decoder=['CSI Lab HE20 v1 / MATLAB ' version('-release') ' WLAN Toolbox'];
out.receivers=cell(1,2);
for n=1:2
    rx=request.receivers(n);
    assert(~isempty(regexp(rx.mac,'^[a-f0-9]{12}$','once')));
    [~,name,ext]=fileparts(rx.path);
    assert(strcmp(name,rx.mac) && strcmp(ext,'.iq8'));
    x=read_pairs(rx);
    rows=cell(1,numel(rx.candidates));
    for j=1:numel(rows)
        hit=rx.candidates(j);
        assert(hit.first==fix(hit.first) && hit.first>=0 && hit.first<size(x,2));
        assert(ismember(string(hit.order),["IQ" "QI"]));
        i=1+strcmp(hit.order,'QI');
        z=complex(x(i,:),x(3-i,:)).';
        r=iq_he_one(z,hit.first);
        r.order=hit.order;
        rows{j}=r;
        fprintf('Rx %d, %s at %d, %s, quality %.4f\n',n,r.order,r.first,r.stage,r.quality);
    end
    out.receivers{n}=struct('mac',rx.mac,'sha256',rx.sha256,'rows',{rows});
end
data=unicode2native(jsonencode(out),'UTF-8');
assert(java.io.File(target).createNewFile(),'Cannot create response');
fid=fopen(target,'wb');
assert(fid~=-1);
guard=onCleanup(@() fclose(fid));
assert(fwrite(fid,data,'uint8')==numel(data));
end

function x=read_pairs(rx)
fid=fopen(rx.path,'rb');
assert(fid~=-1);
guard=onCleanup(@() fclose(fid));
b=fread(fid,358913,'*int8');
assert(ismember(numel(b),[327680 358912]));
md=java.security.MessageDigest.getInstance('SHA-256');
md.update(b);
h=lower(reshape(dec2hex(typecast(md.digest(),'uint8'),2).',1,[]));
assert(strcmp(h,rx.sha256),'Capture changed');
x=reshape(double(b),2,[]);
end

function r=iq_he_one(z,off)
% Decode one candidate from our offline CSI Lab HE20 bench recording.
r=struct("stage","timing","first",off,"last",0,"frame","","quality",0);
bw='CBW20'; fs=20e6;
% Work locally, without changing the time origin in the original record.
origin=max(0,off-48);
x=z(origin+1:min(end,off+10000));
if numel(x)<off-origin+640, return; end
x=x-mean(x);
x=x/sqrt(mean(abs(x).^2));
rel=off-origin;
dt=(0:numel(x)-1)'*(2i*pi/fs);
y=x.*exp(-dt*wlanCoarseCFOEstimate(x(rel+(1:160)),bw));
start=rel;
r.first=origin+start;
y=y.*exp(-dt*wlanFineCFOEstimate(y(start+(161:320)),bw));
y=y(start+1:end);
r.stage="format";
ld=wlanLLTFDemodulate(y(161:320),bw);
n0=max(1e-7,wlanLLTFNoiseEstimate(ld));
fmt=wlanFormatDetect(y(321:640),wlanLLTFChannelEstimate(ld,bw),n0,bw);
if ~strcmp(fmt,'HE-SU'), return; end
r.stage="lsig";
c=wlanHERecoveryConfig('ChannelBandwidth',bw,'PacketFormat','HE-SU');
base=wlanLLTFChannelEstimate(wlanHEDemodulate(y(161:320),'L-LTF',bw),bw);
ls=wlanHEDemodulate(y(321:480),'L-SIG',bw);
ls=wlanHETrackPilotError(ls,base,c,'L-SIG');
ch=wlanPreHEChannelEstimate(ls,base,bw);
di=wlanHEOFDMInfo('L-SIG',bw).DataIndices;
[u,w]=wlanHEEqualize(ls(di,:,:),ch(di,:,:),n0,c,'L-SIG');
[~,bad,li]=wlanLSIGBitRecover(mean(u,2),n0,w);
if bad, return; end
if isfield(li,'Length'), c.LSIGLength=li.Length; else, c.LSIGLength=li.LENGTH; end
r.stage="siga";
sa=wlanHEDemodulate(y(481:640),'HE-SIG-A',bw);
sa=wlanHETrackPilotError(sa,ch,c,'HE-SIG-A');
[u,w]=wlanHEEqualize(sa(di,:,:),ch(di,:,:),n0,c,'HE-SIG-A');
[bits,bad]=wlanHESIGABitRecover(u,n0,w);
if bad, return; end
c=interpretHESIGABits(c,bits);
r.stage="profile";
if c.MCS~=0 || c.RUSize~=242 || c.NumSpaceTimeStreams~=1, return; end
I=wlanFieldIndices(c);
r.last=r.first+I.HEData(2);
if r.last>numel(z) || I.HEData(2)>numel(y), return; end
r.stage="data";
ru=[c.RUSize c.RUIndex];
g=c.GuardInterval;
lt=wlanHEDemodulate(y(I.HELTF(1):I.HELTF(2)),'HE-LTF',bw,g,c.HELTFType,ru);
[h,p]=wlanHELTFChannelEstimate(lt,c);
f=wlanHEOFDMInfo('HE-Data',bw,g,ru);
data=wlanHEDemodulate(y(I.HEData(1):I.HEData(2)),'HE-Data',bw,g,ru);
data=wlanHETrackPilotError(data,p,c,'HE-Data');
noise=max(1e-7,wlanHEDataNoiseEstimate(data(f.PilotIndices,:,:),p,c));
[syms,csi]=wlanHEEqualize(data,h,noise,c,'HE-Data');
payload=wlanHEDataBitRecover(syms(f.DataIndices,:,:),noise,csi(f.DataIndices,:),c);
r.stage="aggregate";
[list,failed,code]=wlanAMPDUDeaggregate(payload,'HE-SU');
if ~strcmp(code,'Success') || any(failed) || numel(list)~=1, return; end
mpdu=lower(reshape(list{1}.',1,[]));
r.stage="identity";
if length(mpdu)~=186 || ~strcmp(mpdu(79:86),'49514231'),return;end
r.frame=string(mpdu);
% L-LTF repetition coefficient, kept separate from the MPDU checksum.
a=y(193:256); b=y(257:320);
r.quality=min(1,abs(a'*b)/(norm(a)*norm(b)));
r.stage="frame";
end
