function hex = sha256File(path)
%SHA256FILE  SHA-256 of the saved bytes. Large company models are streamed on MATLAB.
%   Without a SHA-256 provider the empty result leaves the file unverified.
fid = fopen(path, 'rb');
if fid < 0
    error('twb:io', 'cannot open %s', path);
end
cleanup = onCleanup(@() fclose(fid));
hex = '';
if exist('OCTAVE_VERSION', 'builtin') ~= 0
    bytes = fread(fid, Inf, '*uint8');
    hex = lower(hash('sha256', char(bytes')));
elseif usejava('jvm')
    md = java.security.MessageDigest.getInstance('SHA-256');
    while ~feof(fid)
        bytes = fread(fid, 1024 * 1024, '*uint8');
        if isempty(bytes)
            break;
        end
        md.update(typecast(bytes, 'int8'));
    end
    d = typecast(md.digest(), 'uint8');
    hex = lower(reshape(dec2hex(d, 2)', 1, []));
end
[msg, number] = ferror(fid);
if number ~= 0
    error('twb:io', '%s: %s', path, msg);
end
end
