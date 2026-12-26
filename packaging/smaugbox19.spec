%global pg_prefix %{_libdir}/smaugbox/pgsql-19
# The private libdir is reached via RPATH. Do not satisfy system libpq
# dependencies with these copies or require a system copy of our own libraries.
%global __provides_exclude_from ^%{pg_prefix}/.*$
%global __requires_exclude ^lib(pq|ecpg|ecpg_compat|pgtypes)\.so

Name:           smaugbox19
Version:        %{postgres_version}
Release:        %{postgres_release}.pgdg%{postgres_el_minor}.vector%{vector_version}.pgdg%{vector_release}.%{vector_el_minor}.3%{?dist}
Summary:        PostgreSQL 19 with 32 KiB pages and pgvector
License:        PostgreSQL
URL:            https://github.com/mwheiss/smaugbox
ExclusiveArch:  x86_64
Source0:        postgresql-%{postgres_version}.tar.bz2
Source1:        v%{vector_version}.tar.gz
Source2:        validate.py
Source3:        smaugbox19.service
Source4:        postgresql-19-sysusers.conf
Patch0:         postgresql-19-rpm-pgsql.patch
Patch1:         postgresql-19-conf.patch
Patch2:         postgresql-19-var-run-socket.patch
Patch3:         postgresql-19-perl-rpath.patch
Patch4:         hnsw-32k.patch
Patch5:         postgresql-19-regress-32k.patch

BuildRequires:  gcc, make, bison, flex, perl, patch, python3
BuildRequires:  diffutils, gzip
BuildRequires:  pkgconfig, readline-devel, zlib-devel
BuildRequires:  libicu-devel, lz4-devel, libzstd-devel, openssl-devel
BuildRequires:  libcurl-devel, liburing-devel, systemd-devel, systemd-rpm-macros
%{?systemd_requires}

%description
PostgreSQL 19, client tools, and pgvector built together from PGDG sources.
This build uses 32 KiB database pages and supports up to 8000 vector,
16000 halfvec, and 256000 bit dimensions in HNSW indexes.

%prep
%setup -q -n postgresql-%{postgres_version} -a 1
%patch -P 0 -p0
%patch -P 1 -p0
%patch -P 2 -p0
%patch -P 3 -p0
pushd pgvector-%{vector_version}
%patch -P 4 -p1 -F 0
popd
%patch -P 5 -p1 -F 0

%build
export CFLAGS="%{optflags}"
./configure --prefix=%{pg_prefix} --with-blocksize=32 --enable-rpath \
    --with-icu --with-lz4 --with-zstd --with-openssl --with-libcurl \
    --with-liburing --with-systemd --with-system-tzdata=%{_datadir}/zoneinfo
%make_build world-bin

%install
make DESTDIR=%{buildroot} install-world-bin
export LD_LIBRARY_PATH="%{buildroot}%{pg_prefix}/lib"
pg_config="%{buildroot}%{pg_prefix}/bin/pg_config"
test "$("$pg_config" --pkglibdir)" = "%{buildroot}%{pg_prefix}/lib"
test "$("$pg_config" --sharedir)" = "%{buildroot}%{pg_prefix}/share"
grep -qx '#define BLCKSZ 32768' "$("$pg_config" --includedir-server)/pg_config.h"
# PGXS sees the staged libdir. Keep it out of the extension's RUNPATH
# and map staged header names back to the installed paths in debuginfo.
%make_build -C pgvector-%{vector_version} PG_CONFIG="$pg_config" \
    enable_rpath=no COPT="-ffile-prefix-map=%{buildroot}="
make -C pgvector-%{vector_version} PG_CONFIG="$pg_config" enable_rpath=no install
install -Dm0644 %{SOURCE3} %{buildroot}%{_unitdir}/smaugbox19.service
install -Dm0644 %{SOURCE4} %{buildroot}%{_sysusersdir}/smaugbox19.conf
install -d -m0700 %{buildroot}%{_sharedstatedir}/pgsql/smaugbox19
cp pgvector-%{vector_version}/LICENSE pgvector-LICENSE

%check
export LC_ALL=C.UTF-8
prefix="%{buildroot}%{pg_prefix}"
export LD_LIBRARY_PATH="$prefix/lib"
export PATH="$prefix/bin:$PATH"

# Run the upstream schedule against the staged binaries. regress.so is a
# test module in the build tree and is never installed in the server RPM.
make -C src/test/regress all
regress="$PWD/src/test/regress"
printf 'logging_collector = off\n' > core-test.conf
if ! "$prefix/lib/pgxs/src/test/regress/pg_regress" \
    --bindir="$prefix/bin" --dlpath="$regress" \
    --inputdir="$regress" --expecteddir="$regress" --outputdir="$PWD/core-results" \
    --temp-instance="$PWD/core-cluster" --temp-config="$PWD/core-test.conf" \
    --no-locale --encoding=UTF8 --max-connections=8 --max-concurrent-tests=20 \
    --schedule="$regress/parallel_schedule" > core-test.log 2>&1; then
    cat core-test.log
    for log in core-results/regression.diffs core-results/log/initdb.log; do
        if test -s "$log"; then cat "$log"; fi
    done
    exit 1
fi
cat core-test.log
# An upstream update may add cases. Catch a truncated or missing schedule.
test "$(grep -c '^ok ' core-test.log)" -ge 243

python3 %{SOURCE2} "$prefix/bin"

%pre
%sysusers_create_package %{name} %{SOURCE4}

%post
%systemd_post smaugbox19.service

%preun
%systemd_preun smaugbox19.service

%postun
%systemd_postun smaugbox19.service

%files
%license COPYRIGHT pgvector-LICENSE
%dir %{_libdir}/smaugbox
%{pg_prefix}
%{_unitdir}/smaugbox19.service
%{_sysusersdir}/smaugbox19.conf
%attr(0700,postgres,postgres) %dir %{_sharedstatedir}/pgsql/smaugbox19

%changelog
* Sat Dec 26 2026 SmaugBox maintainers - 19.0-1.pgdg3.vector1.0.0.pgdg1.3.3
- Validate the staged PostgreSQL binaries against the 32 KiB regression profile.

* Sat Dec 26 2026 SmaugBox maintainers - 19.0-1.pgdg3.vector1.0.0.pgdg1.3.2
- Build the matched server and extension with 32 KiB data pages.
