using System.Globalization;
using Jellyfin.Data.Enums;
using Jellyfin.Plugin.Hana.Configuration;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.Providers;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Hana;

/// <summary>Looks up movie metadata in Hana's REST API.</summary>
public class HanaMetadataProvider(IHttpClientFactory clients, ILogger<HanaMetadataProvider> logger)
    : IRemoteMetadataProvider<Movie, MovieInfo>, IHasOrder
{
    /// <summary>Provider id key stored on items.</summary>
    public const string ProviderKey = "Hana";

    /// <inheritdoc />
    public string Name => "Hana";

    /// <inheritdoc />
    public int Order => 0;

    internal static HttpClient CreateClient(IHttpClientFactory clients, PluginConfiguration config)
    {
        var http = clients.CreateClient();
        http.Timeout = TimeSpan.FromSeconds(Math.Max(10, config.TimeoutSeconds));
        return http;
    }

    internal static bool TryGetProviderId(IDictionary<string, string> providerIds, out string? id)
    {
        return providerIds.TryGetValue(ProviderKey, out id) && !string.IsNullOrWhiteSpace(id);
    }

    /// <summary>
    /// Resolve the release id for an item: stored provider id first, then the
    /// server's parser on the file name / folder / item name. Suffixes such as
    /// -4K, -U, -LTX, -C are understood by the server and stripped.
    /// </summary>
    internal static async Task<ScraperClient.IdInfo?> ResolveAsync(
        HttpClient http, string baseUrl, IDictionary<string, string> providerIds,
        string? path, string? name, string? originalTitle, CancellationToken cancellationToken)
    {
        var fromPath = string.IsNullOrWhiteSpace(path) ? null : path;
        if (TryGetProviderId(providerIds, out var stored))
        {
            // keep the stored id, but still learn this file's suffixes (tags)
            var info = fromPath is null ? null : await ScraperClient.ResolveAsync(http, baseUrl, fromPath, cancellationToken).ConfigureAwait(false);
            return new ScraperClient.IdInfo
            {
                CanonicalId = stored!,
                Suffixes = info is not null && info.CanonicalId == stored ? info.Suffixes : new List<string>()
            };
        }

        foreach (var candidate in new[] { fromPath, name, originalTitle })
        {
            if (string.IsNullOrWhiteSpace(candidate))
            {
                continue;
            }

            var info = await ScraperClient.ResolveAsync(http, baseUrl, candidate, cancellationToken).ConfigureAwait(false);
            if (info is not null && !string.IsNullOrWhiteSpace(info.CanonicalId))
            {
                return info;
            }
        }

        return null;
    }

    /// <inheritdoc />
    public async Task<MetadataResult<Movie>> GetMetadata(MovieInfo info, CancellationToken cancellationToken)
    {
        var result = new MetadataResult<Movie>();
        var config = Plugin.Instance?.Configuration;
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl))
        {
            return result;
        }

        using var http = CreateClient(clients, config);
        ScraperClient.Release? release;
        ScraperClient.IdInfo? id;
        try
        {
            id = await ResolveAsync(http, config.ScraperBaseUrl, info.ProviderIds, info.Path, info.Name, info.OriginalTitle, cancellationToken).ConfigureAwait(false);
            if (id is null)
            {
                logger.LogDebug("Hana: no release id in {Path}", info.Path ?? info.Name);
                return result;
            }

            release = await ScraperClient.GetReleaseAsync(http, config.ScraperBaseUrl, id.CanonicalId, config.ScrapeOnDemand, cancellationToken).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            logger.LogWarning("Hana metadata request timed out for {Name}", info.Name);
            return result;
        }

        if (release is null)
        {
            logger.LogInformation("Hana has no metadata for {Id}", id.CanonicalId);
            return result;
        }

        var releaseId = string.IsNullOrWhiteSpace(release.Id) ? id.CanonicalId : release.Id;
        var title = FirstNonBlank(release.TitleEn, release.TitleOrig) ?? releaseId;
        var movie = new Movie
        {
            Name = FormatTitle(config.TitleFormat, releaseId, title, release.TitleOrig),
            OriginalTitle = release.TitleOrig,
            Overview = FirstNonBlank(release.OverviewEn, release.OverviewOrig)
        };
        movie.ProviderIds[ProviderKey] = releaseId;

        var studio = FirstNonBlank(release.StudioLabel, release.StudioOrig);
        if (studio is not null)
        {
            movie.Studios = [studio];
        }

        var date = ReleaseDate(release.ReleaseDate);
        if (date is not null)
        {
            movie.PremiereDate = date;
            movie.ProductionYear = date.Value.Year;
        }

        if (!string.IsNullOrWhiteSpace(config.OfficialRating))
        {
            movie.OfficialRating = config.OfficialRating;
        }

        movie.Genres = release.Genres
            .Select(g => FirstNonBlank(g.En, g.Original))
            .OfType<string>()
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToArray();

        if (config.AddTags)
        {
            var tags = new List<string>();
            AddIf(tags, FirstNonBlank(release.LabelEn, release.Label), "Label: ");
            AddIf(tags, FirstNonBlank(release.SeriesEn, release.Series), "Series: ");
            foreach (var suffix in id.Suffixes)
            {
                var label = release.Variants.FirstOrDefault(v => string.Equals(v.Suffix, suffix, StringComparison.OrdinalIgnoreCase))?.Label;
                AddIf(tags, label ?? suffix, string.Empty);
            }

            movie.Tags = tags.Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
        }

        result.Item = movie;
        result.HasMetadata = true;

        var haveDirector = false;
        foreach (var person in release.People.Where(p => !string.IsNullOrWhiteSpace(p.Name)))
        {
            var isDirector = string.Equals(person.Role, "director", StringComparison.OrdinalIgnoreCase);
            haveDirector |= isDirector;
            var personInfo = new PersonInfo
            {
                Name = config.PreferEnglishNames ? FirstNonBlank(person.NameEn, person.Name)! : person.Name!,
                Type = isDirector ? PersonKind.Director : PersonKind.Actor,
                // shown under the name: the stage name this film credited
                Role = string.IsNullOrWhiteSpace(person.CreditedAs) ? null : "as " + person.CreditedAs,
                ImageUrl = person.ImageUrl
            };
            if (!string.IsNullOrWhiteSpace(person.PersonId))
            {
                personInfo.ProviderIds[ProviderKey] = person.PersonId;
            }

            result.AddPerson(personInfo);
        }

        if (!haveDirector && !string.IsNullOrWhiteSpace(release.Director))
        {
            result.AddPerson(new PersonInfo { Name = release.Director, Type = PersonKind.Director });
        }

        if (release.Pending)
        {
            logger.LogInformation("Hana: translation for {Id} still pending; refresh later for English text", releaseId);
        }

        return result;
    }

    /// <inheritdoc />
    public async Task<IEnumerable<RemoteSearchResult>> GetSearchResults(MovieInfo info, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl))
        {
            return [];
        }

        using var http = CreateClient(clients, config);
        try
        {
            var id = await ResolveAsync(http, config.ScraperBaseUrl, info.ProviderIds, null, info.Name, info.OriginalTitle, cancellationToken).ConfigureAwait(false);
            if (id is not null)
            {
                var release = await ScraperClient.GetReleaseAsync(http, config.ScraperBaseUrl, id.CanonicalId, config.ScrapeOnDemand, cancellationToken).ConfigureAwait(false);
                if (release is not null)
                {
                    return [ToSearchResult(config, release)];
                }
            }

            var query = info.Name;
            if (string.IsNullOrWhiteSpace(query))
            {
                return [];
            }

            var hits = await ScraperClient.SearchAsync(http, config.ScraperBaseUrl, query, cancellationToken).ConfigureAwait(false);
            return hits.Where(h => !string.IsNullOrWhiteSpace(h.Id)).Select(h => ToSearchResult(config, h)).ToArray();
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            logger.LogWarning("Hana search timed out");
            return [];
        }
    }

    /// <inheritdoc />
    public Task<HttpResponseMessage> GetImageResponse(string url, CancellationToken cancellationToken) =>
        HanaImageProvider.FetchImageAsync(clients, url, cancellationToken);

    private RemoteSearchResult ToSearchResult(PluginConfiguration config, ScraperClient.Release release)
    {
        var date = ReleaseDate(release.ReleaseDate);
        var title = FirstNonBlank(release.TitleEn, release.TitleOrig) ?? release.Id;
        var result = new RemoteSearchResult
        {
            Name = FormatTitle(config.TitleFormat, release.Id, title, release.TitleOrig),
            SearchProviderName = Name,
            PremiereDate = date,
            ProductionYear = date?.Year,
            Overview = FirstNonBlank(release.OverviewEn, release.OverviewOrig),
            ImageUrl = HanaImageProvider.PickUrl(config.ScraperBaseUrl, release.Images, "poster")
        };
        result.ProviderIds[ProviderKey] = release.Id;
        return result;
    }

    internal static string FormatTitle(string? format, string id, string title, string? original)
    {
        var f = string.IsNullOrWhiteSpace(format) ? "{title}" : format;
        return f.Replace("{id}", id, StringComparison.OrdinalIgnoreCase)
            .Replace("{title_orig}", original ?? title, StringComparison.OrdinalIgnoreCase)
            .Replace("{title}", title, StringComparison.OrdinalIgnoreCase)
            .Trim();
    }

    private static void AddIf(List<string> tags, string? value, string prefix)
    {
        if (!string.IsNullOrWhiteSpace(value))
        {
            tags.Add(prefix + value.Trim());
        }
    }

    private static DateTime? ReleaseDate(string? value) =>
        DateTime.TryParseExact(value, "yyyy-MM-dd", CultureInfo.InvariantCulture,
            DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal, out var date)
            ? date
            : null;

    private static string? FirstNonBlank(string? preferred, string? fallback) =>
        !string.IsNullOrWhiteSpace(preferred) ? preferred : !string.IsNullOrWhiteSpace(fallback) ? fallback : null;
}
